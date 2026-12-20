"""The maker tools' image browsers: TMDB's and Apple TV's images, a title's description and its seasons.
TheTVDB's and fanart.tv's images are in test_tvdb_api.py and test_fanart_api.py."""
from unittest.mock import MagicMock, patch

import pytest
import requests

import services.apple_tv as apple_tv
from api import maker_images
from api.maker_images import _build_lang_params, _build_tmdb_images
from models.setting import Setting


# ---------------------------------------------------------------------------
# _build_lang_params
# ---------------------------------------------------------------------------


def test_build_lang_params_all_returns_none():
    assert _build_lang_params("all") is None


def test_build_lang_params_en_textless_returns_en_null():
    assert _build_lang_params("en+textless") == "en,null"


def test_build_lang_params_specific_language_returns_code():
    assert _build_lang_params("ja") == "ja"
    assert _build_lang_params("fr") == "fr"
    assert _build_lang_params("zh") == "zh"


# ---------------------------------------------------------------------------
# _build_tmdb_images
# ---------------------------------------------------------------------------


def test_build_tmdb_images_maps_fields_correctly():
    raw = [{
        "file_path": "/abc123.jpg",
        "width": 1000,
        "height": 1500,
        "iso_639_1": "en",
        "vote_average": 8.5,
    }]
    result = _build_tmdb_images(raw)
    assert len(result) == 1
    img = result[0]
    assert img.file_path == "/abc123.jpg"
    assert img.width == 1000
    assert img.height == 1500
    assert img.language == "en"
    assert img.vote_average == 8.5
    assert img.url_thumb == "https://image.tmdb.org/t/p/w300/abc123.jpg"
    assert img.url_full == "https://image.tmdb.org/t/p/original/abc123.jpg"


def test_build_tmdb_images_textless_sets_language_none():
    raw = [{"file_path": "/tl.jpg", "width": 1000, "height": 1500, "iso_639_1": None, "vote_average": 7.0}]
    result = _build_tmdb_images(raw)
    assert result[0].language is None


def test_build_tmdb_images_skips_entries_without_file_path():
    raw = [
        {"file_path": "", "width": 100, "height": 100, "iso_639_1": "en", "vote_average": 5.0},
        {"file_path": "/ok.jpg", "width": 500, "height": 750, "iso_639_1": "en", "vote_average": 6.0},
    ]
    result = _build_tmdb_images(raw)
    assert len(result) == 1
    assert result[0].file_path == "/ok.jpg"


def test_build_tmdb_images_uses_custom_thumb_size():
    raw = [{"file_path": "/bg.jpg", "width": 1920, "height": 1080, "iso_639_1": "en", "vote_average": 7.0}]
    result = _build_tmdb_images(raw, size_thumb="w780")
    assert result[0].url_thumb == "https://image.tmdb.org/t/p/w780/bg.jpg"


# ---------------------------------------------------------------------------
# API: GET /api/maker-tools/tmdb/images
# ---------------------------------------------------------------------------

_FAKE_IMAGES_RESPONSE = {
    "posters": [
        {"file_path": "/p1.jpg", "width": 1000, "height": 1500, "iso_639_1": "en", "vote_average": 8.0},
        {"file_path": "/p2.jpg", "width": 1000, "height": 1500, "iso_639_1": None, "vote_average": 9.0},
    ],
    "backdrops": [
        {"file_path": "/b1.jpg", "width": 1920, "height": 1080, "iso_639_1": "en", "vote_average": 7.5},
    ],
    "logos": [],
}


def _seed_tmdb_key(test_db, key: str = "testkey123") -> None:
    test_db.add(Setting(key="tmdb_api_key", value=key))
    test_db.commit()


def test_tmdb_images_returns_sorted_results(client, test_db):
    _seed_tmdb_key(test_db)
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = _FAKE_IMAGES_RESPONSE

    with patch("services.tmdb.requests.get", return_value=mock_resp):
        response = client.get("/api/maker-tools/tmdb/images?tmdb_id=1396&media_type=tv&language=en%2Btextless")

    assert response.status_code == 200
    data = response.json()
    # Textless poster (language=null) should sort first
    assert data["posters"][0]["language"] is None
    assert len(data["posters"]) == 2
    assert len(data["backdrops"]) == 1
    assert data["logos"] == []


def test_a_gallery_is_answered_with_these_fields_and_no_others(client, test_db):
    _seed_tmdb_key(test_db)
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = _FAKE_IMAGES_RESPONSE

    with patch("services.tmdb.requests.get", return_value=mock_resp):
        response = client.get("/api/maker-tools/tmdb/images?tmdb_id=990001&media_type=movie&language=en%2Btextless")

    def image(path, width, height, language, votes, thumb="w300"):
        return {"file_path": path, "width": width, "height": height, "language": language, "vote_average": votes,
                "url_thumb": f"https://image.tmdb.org/t/p/{thumb}{path}", "url_full": f"https://image.tmdb.org/t/p/original{path}", "origin": None}

    assert response.json() == {
        "posters": [image("/p2.jpg", 1000, 1500, None, 9.0), image("/p1.jpg", 1000, 1500, "en", 8.0)],
        "backdrops": [image("/b1.jpg", 1920, 1080, "en", 7.5, thumb="w780")],
        "logos": [],
        "season_posters": None,
    }


def test_tmdb_images_reports_the_seasons_with_a_poster(client, test_db):
    """Shows carry the seasons TMDB has a poster for, read off the show record's per-season
    primary poster (the same cached call tv-details makes)."""
    _seed_tmdb_key(test_db)

    def fake_get(url, params=None, timeout=None):
        resp = MagicMock()
        resp.status_code = 200
        resp.json.return_value = _FAKE_IMAGES_RESPONSE if url.endswith("/images") else _FAKE_TV_DETAILS
        return resp

    with patch("services.tmdb.requests.get", side_effect=fake_get):
        show = client.get("/api/maker-tools/tmdb/images?tmdb_id=1399&media_type=tv")
        movie = client.get("/api/maker-tools/tmdb/images?tmdb_id=603&media_type=movie")

    assert show.status_code == 200
    assert show.json()["season_posters"] == [0, 1]      # season 2 has no poster_path
    assert movie.json()["season_posters"] is None


def test_tmdb_images_leaves_the_season_hint_unknown_when_the_show_record_fails(client, test_db):
    _seed_tmdb_key(test_db)

    def fake_get(url, params=None, timeout=None):
        resp = MagicMock()
        resp.status_code = 200 if url.endswith("/images") else 500
        if resp.status_code == 500:
            resp.raise_for_status.side_effect = requests.HTTPError("500 Error")  # as the requests library does
        resp.json.return_value = _FAKE_IMAGES_RESPONSE
        return resp

    with patch("services.tmdb.requests.get", side_effect=fake_get):
        response = client.get("/api/maker-tools/tmdb/images?tmdb_id=1398&media_type=tv")

    assert response.status_code == 200
    assert len(response.json()["posters"]) == 2
    assert response.json()["season_posters"] is None


def test_tmdb_images_invalid_media_type_returns_400(client, test_db):
    _seed_tmdb_key(test_db)
    response = client.get("/api/maker-tools/tmdb/images?tmdb_id=1&media_type=podcast&language=en")
    assert response.status_code == 400


def test_tmdb_images_serves_a_person_profile_photos_as_posters(client, test_db):
    """A person request's card browses the person's photos, not the show or movie sharing its id."""
    _seed_tmdb_key(test_db)
    seen: list[str] = []

    def fake_get(url, params=None, timeout=None):
        seen.append(url)
        resp = MagicMock()
        resp.status_code = 200
        resp.json.return_value = {"profiles": [
            {"file_path": "/face.jpg", "width": 1000, "height": 1500, "iso_639_1": None, "vote_average": 5.0},
        ]}
        return resp

    with patch("services.tmdb.requests.get", side_effect=fake_get):
        response = client.get("/api/maker-tools/tmdb/images?tmdb_id=424242&media_type=person")

    assert response.status_code == 200
    assert seen == ["https://api.themoviedb.org/3/person/424242/images"]
    body = response.json()
    assert [p["file_path"] for p in body["posters"]] == ["/face.jpg"]
    assert body["backdrops"] == []
    assert body["logos"] == []
    assert body["season_posters"] is None


def test_tmdb_images_no_api_key_returns_400(client):
    # No TMDB key seeded
    response = client.get("/api/maker-tools/tmdb/images?tmdb_id=1&media_type=movie&language=en")
    assert response.status_code == 400
    assert "api key" in response.json()["detail"].lower()


def test_tmdb_images_tmdb_401_returns_400(client, test_db):
    _seed_tmdb_key(test_db)
    mock_resp = MagicMock()
    mock_resp.status_code = 401
    mock_resp.raise_for_status.side_effect = requests.HTTPError("401 Error")  # as the requests library does

    with patch("services.tmdb.requests.get", return_value=mock_resp):
        response = client.get("/api/maker-tools/tmdb/images?tmdb_id=1&media_type=movie&language=en")

    assert response.status_code == 400
    assert "invalid tmdb api key" in response.json()["detail"].lower()


def test_tmdb_images_tmdb_502_returns_502(client, test_db):
    _seed_tmdb_key(test_db)
    mock_resp = MagicMock()
    mock_resp.status_code = 503
    mock_resp.raise_for_status.side_effect = requests.HTTPError("503 Error")  # as the requests library does

    with patch("services.tmdb.requests.get", return_value=mock_resp):
        response = client.get("/api/maker-tools/tmdb/images?tmdb_id=1&media_type=movie&language=en")

    assert response.status_code == 502


def test_tmdb_images_invalid_language_falls_back_to_en_textless(client, test_db):
    _seed_tmdb_key(test_db)
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {"posters": [], "backdrops": [], "logos": []}

    with patch("services.tmdb.requests.get", return_value=mock_resp) as mock_get:
        client.get("/api/maker-tools/tmdb/images?tmdb_id=1&media_type=movie&language=INVALID!")

    # Should have fallen back and passed "en,null" for include_image_language
    call_params = mock_get.call_args[1]["params"]
    assert call_params.get("include_image_language") == "en,null"


def test_tmdb_images_language_all_omits_include_image_language(client, test_db):
    _seed_tmdb_key(test_db)
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {"posters": [], "backdrops": [], "logos": []}

    with patch("services.tmdb.requests.get", return_value=mock_resp) as mock_get:
        client.get("/api/maker-tools/tmdb/images?tmdb_id=1&media_type=movie&language=all")

    call_params = mock_get.call_args[1]["params"]
    assert "include_image_language" not in call_params


def _collection_get(responses: dict[str, object]):
    """requests.get stand-in answering by URL; a value that is an int is served as that status."""
    def fake_get(url, params=None, timeout=None, **_):
        mock_resp = MagicMock()
        body = responses.get(url)
        if isinstance(body, int):
            mock_resp.status_code = body
            return mock_resp
        assert body is not None, f"unexpected TMDB call {url}"
        mock_resp.status_code = 200
        mock_resp.json.return_value = body
        return mock_resp
    return fake_get


_COLLECTION_PARTS = {
    "id": 86311,
    "name": "The Avengers Collection",
    "parts": [
        {"id": 99861, "title": "Avengers: Age of Ultron", "release_date": "2015-04-22"},
        {"id": 24428, "title": "The Avengers", "release_date": "2012-04-25"},
        {"id": 299536, "title": "Avengers: Infinity War", "release_date": "2018-04-25"},
    ],
}


def test_tmdb_images_collection_borrows_first_movie_logos(client, test_db):
    _seed_tmdb_key(test_db)
    responses = {
        "https://api.themoviedb.org/3/collection/86311/images": {
            "posters": [{"file_path": "/cp.jpg", "width": 1000, "height": 1500, "iso_639_1": "en", "vote_average": 5.0}],
            "backdrops": [{"file_path": "/cb.jpg", "width": 1920, "height": 1080, "iso_639_1": None, "vote_average": 5.0}],
            "logos": [],
        },
        "https://api.themoviedb.org/3/collection/86311": _COLLECTION_PARTS,
        "https://api.themoviedb.org/3/movie/24428/images": {
            "logos": [
                {"file_path": "/l_en.png", "width": 800, "height": 300, "iso_639_1": "en", "vote_average": 6.0},
                {"file_path": "/l_tl.png", "width": 900, "height": 300, "iso_639_1": None, "vote_average": 4.0},
            ],
        },
    }

    with patch("services.tmdb.requests.get", side_effect=_collection_get(responses)) as mock_get:
        response = client.get("/api/maker-tools/tmdb/images?tmdb_id=86311&media_type=collection&language=en%2Btextless")

    assert response.status_code == 200
    data = response.json()
    # The collection's own posters and backdrops are untouched.
    assert [p["file_path"] for p in data["posters"]] == ["/cp.jpg"]
    assert [b["file_path"] for b in data["backdrops"]] == ["/cb.jpg"]
    # Logos come from the earliest release only (not the first-listed), tagged with its title, and
    # follow the gallery's textless-first order.
    assert [l["file_path"] for l in data["logos"]] == ["/l_tl.png", "/l_en.png"]
    assert {l["origin"] for l in data["logos"]} == {"The Avengers"}
    called = [c.args[0] for c in mock_get.call_args_list]
    assert "https://api.themoviedb.org/3/movie/99861/images" not in called
    assert "https://api.themoviedb.org/3/movie/299536/images" not in called
    # The member lookup carries the gallery's language filter, like the collection's own call.
    member_call = next(c for c in mock_get.call_args_list if c.args[0].endswith("/movie/24428/images"))
    assert member_call.kwargs["params"].get("include_image_language") == "en,null"


def test_tmdb_images_collection_keeps_gallery_when_borrow_fails(client, test_db):
    _seed_tmdb_key(test_db)
    responses = {
        "https://api.themoviedb.org/3/collection/86311/images": {
            "posters": [{"file_path": "/cp.jpg", "width": 1000, "height": 1500, "iso_639_1": "en", "vote_average": 5.0}],
            "backdrops": [],
            "logos": [],
        },
        "https://api.themoviedb.org/3/collection/86311": 503,
    }

    with patch("services.tmdb.requests.get", side_effect=_collection_get(responses)):
        response = client.get("/api/maker-tools/tmdb/images?tmdb_id=86311&media_type=collection&language=en%2Btextless")

    assert response.status_code == 200
    data = response.json()
    assert [p["file_path"] for p in data["posters"]] == ["/cp.jpg"]
    assert data["logos"] == []


def test_tmdb_images_movie_does_not_look_up_collection_members(client, test_db):
    _seed_tmdb_key(test_db)
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {"posters": [], "backdrops": [], "logos": []}

    with patch("services.tmdb.requests.get", return_value=mock_resp) as mock_get:
        response = client.get("/api/maker-tools/tmdb/images?tmdb_id=24428&media_type=movie&language=en")

    assert response.status_code == 200
    assert mock_get.call_count == 1
    assert response.json()["logos"] == []


# ---------------------------------------------------------------------------
# API: GET /api/maker-tools/tv-details
# ---------------------------------------------------------------------------

_FAKE_TV_DETAILS = {
    "number_of_seasons": 2,
    "type": "Miniseries",
    "seasons": [
        {"season_number": 0, "name": "Specials", "episode_count": 3, "air_date": "2020-01-01", "poster_path": "/sp.jpg"},
        {"season_number": 1, "name": "Season 1", "episode_count": 10, "air_date": "2020-06-01", "poster_path": "/s1.jpg"},
        {"season_number": 2, "name": "Season 2", "episode_count": 8, "air_date": "2021-06-01", "poster_path": ""},
    ],
}


def test_a_shows_seasons_are_answered_with_these_fields_and_no_others(client, test_db):
    _seed_tmdb_key(test_db)
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = _FAKE_TV_DETAILS

    with patch("services.tmdb.requests.get", return_value=mock_resp):
        response = client.get("/api/maker-tools/tv-details?tmdb_id=990002")

    seasons = [
        {"season_number": 0, "name": "Specials", "episode_count": 3, "air_date": "2020-01-01", "poster_url": "https://image.tmdb.org/t/p/w185/sp.jpg", "has_air_date": True},
        {"season_number": 1, "name": "Season 1", "episode_count": 10, "air_date": "2020-06-01", "poster_url": "https://image.tmdb.org/t/p/w185/s1.jpg", "has_air_date": True},
        {"season_number": 2, "name": "Season 2", "episode_count": 8, "air_date": "2021-06-01", "poster_url": None, "has_air_date": True},
    ]
    assert response.json() == {
        "season_count": 2, "seasons": seasons, "series_type": "Miniseries", "season_source": "tmdb", "tmdb_found": True,
        "tmdb_seasons": seasons, "tvdb_seasons": [],
    }


def test_tmdb_tv_details_returns_seasons(client, test_db):
    _seed_tmdb_key(test_db)
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = _FAKE_TV_DETAILS

    with patch("services.tmdb.requests.get", return_value=mock_resp):
        response = client.get("/api/maker-tools/tv-details?tmdb_id=1396")

    assert response.status_code == 200
    data = response.json()
    assert data["season_count"] == 2
    assert data["series_type"] == "Miniseries"
    assert len(data["seasons"]) == 3

    specials = data["seasons"][0]
    assert specials["season_number"] == 0
    assert specials["name"] == "Specials"
    assert specials["episode_count"] == 3
    assert specials["poster_url"] == "https://image.tmdb.org/t/p/w185/sp.jpg"

    # Season with no poster_path → poster_url should be None
    s2 = data["seasons"][2]
    assert s2["poster_url"] is None


def test_overview_carries_the_original_language(client, test_db):
    """The request card shows a title's original language next to an original-language ask."""
    _seed_tmdb_key(test_db)
    resp = MagicMock()
    resp.status_code = 200
    resp.json.return_value = {"overview": "Seoul.", "poster_path": "/p.jpg", "original_language": "KO"}

    with patch("services.tmdb.requests.get", return_value=resp):
        data = client.get("/api/maker-tools/tmdb/overview?tmdb_id=1&media_type=tv").json()

    assert data["original_language"] == "ko"
    assert data["poster_url"] == "https://image.tmdb.org/t/p/w185/p.jpg"


def test_overview_without_an_original_language_returns_none(client, test_db):
    _seed_tmdb_key(test_db)
    resp = MagicMock()
    resp.status_code = 200
    resp.json.return_value = {"overview": "A collection."}

    with patch("services.tmdb.requests.get", return_value=resp):
        data = client.get("/api/maker-tools/tmdb/overview?tmdb_id=2&media_type=collection").json()

    assert data["original_language"] is None


def test_overview_flags_anime_from_the_tmdb_keyword(client, test_db):
    """TMDB has no anime genre; its "anime" keyword rides the same cached details read."""
    _seed_tmdb_key(test_db)
    resp = MagicMock()
    resp.status_code = 200
    resp.json.return_value = {
        "overview": "Titans.", "original_language": "ja", "origin_country": ["JP"],
        "genres": [{"id": 16, "name": "Animation"}],
        "keywords": {"results": [{"id": 210024, "name": "anime"}]},
    }

    with patch("services.tmdb.requests.get", return_value=resp) as get:
        data = client.get("/api/maker-tools/tmdb/overview?tmdb_id=1429&media_type=tv").json()

    assert data["anime"] is True
    assert get.call_args.kwargs["params"]["append_to_response"] == "keywords"


def test_overview_treats_untagged_japanese_animation_as_anime(client, test_db):
    _seed_tmdb_key(test_db)
    resp = MagicMock()
    resp.status_code = 200
    resp.json.return_value = {
        "overview": "A bathhouse.", "original_language": "ja",
        "production_countries": [{"iso_3166_1": "JP"}],
        "genres": [{"id": 16, "name": "Animation"}, {"id": 14, "name": "Fantasy"}],
        "keywords": {"keywords": [{"id": 1, "name": "witch"}]},
    }

    with patch("services.tmdb.requests.get", return_value=resp):
        data = client.get("/api/maker-tools/tmdb/overview?tmdb_id=129&media_type=movie").json()

    assert data["anime"] is True


def test_overview_keeps_western_animation_out_of_anime(client, test_db):
    _seed_tmdb_key(test_db)
    resp = MagicMock()
    resp.status_code = 200
    resp.json.return_value = {
        "overview": "Springfield.", "original_language": "en", "origin_country": ["US"],
        "genres": [{"id": 16, "name": "Animation"}, {"id": 35, "name": "Comedy"}],
        "keywords": {"results": [{"id": 2, "name": "dysfunctional family"}]},
    }

    with patch("services.tmdb.requests.get", return_value=resp):
        data = client.get("/api/maker-tools/tmdb/overview?tmdb_id=456&media_type=tv").json()

    assert data["anime"] is False


def test_overview_reads_a_person_biography_and_profile_photo(client, test_db):
    _seed_tmdb_key(test_db)
    resp = MagicMock()
    resp.status_code = 200
    resp.json.return_value = {"biography": "Born in Syracuse.", "profile_path": "/tc.jpg"}

    with patch("services.tmdb.requests.get", return_value=resp) as get:
        data = client.get("/api/maker-tools/tmdb/overview?tmdb_id=424243&media_type=person").json()

    assert get.call_args[0][0] == "https://api.themoviedb.org/3/person/424243"
    assert data == {
        "overview": "Born in Syracuse.",
        "poster_url": "https://image.tmdb.org/t/p/w185/tc.jpg",
        "original_language": None,
        "anime": False,
    }


# --- TMDB response cache -----------------------------------------------------------------
# A list view mounts ~50 cards, each fetching details + an overview, and revisiting the page
# used to repeat every one of them.

def test_repeat_reads_are_served_from_cache(client, test_db):
    _seed_tmdb_key(test_db)
    calls = []

    def counting_get(*args, **kwargs):
        calls.append(1)
        resp = MagicMock()
        resp.status_code = 200
        resp.json.return_value = {"overview": "Same title, asked for twice."}
        return resp

    with patch("services.tmdb.requests.get", side_effect=counting_get):
        first = client.get("/api/maker-tools/tmdb/overview?tmdb_id=78&media_type=movie")
        second = client.get("/api/maker-tools/tmdb/overview?tmdb_id=78&media_type=movie")

    assert first.json() == second.json()
    assert len(calls) == 1


def test_cache_is_keyed_per_title(client, test_db):
    _seed_tmdb_key(test_db)
    calls = []

    def counting_get(*args, **kwargs):
        calls.append(1)
        resp = MagicMock()
        resp.status_code = 200
        resp.json.return_value = {"overview": "x"}
        return resp

    with patch("services.tmdb.requests.get", side_effect=counting_get):
        client.get("/api/maker-tools/tmdb/overview?tmdb_id=78&media_type=movie")
        client.get("/api/maker-tools/tmdb/overview?tmdb_id=79&media_type=movie")
        client.get("/api/maker-tools/tmdb/overview?tmdb_id=78&media_type=tv")

    assert len(calls) == 3   # different id, and different media type, are different reads


# --- GET /api/maker-tools/tmdb/overview -------------------------------------------------
# Unmatched cards carry ids but no TMDB text, so they look the description up on render.

def test_tmdb_overview_returns_the_description(client, test_db):
    _seed_tmdb_key(test_db)
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {"overview": "A blade runner must pursue replicants."}

    with patch("services.tmdb.requests.get", return_value=mock_resp):
        response = client.get("/api/maker-tools/tmdb/overview?tmdb_id=78&media_type=movie")

    assert response.status_code == 200
    assert response.json()["overview"] == "A blade runner must pursue replicants."


def test_a_description_is_answered_with_these_fields_and_no_others(client, test_db):
    _seed_tmdb_key(test_db)
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {"overview": "A blade runner must pursue replicants.", "poster_path": "/br.jpg", "original_language": "EN"}

    with patch("services.tmdb.requests.get", return_value=mock_resp):
        response = client.get("/api/maker-tools/tmdb/overview?tmdb_id=990003&media_type=movie")

    assert response.json() == {
        "overview": "A blade runner must pursue replicants.", "poster_url": "https://image.tmdb.org/t/p/w185/br.jpg",
        "original_language": "en", "anime": False,
    }


def test_tmdb_overview_lets_the_browser_keep_it_for_a_day(client, test_db):
    _seed_tmdb_key(test_db)
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {"overview": "A blade runner must pursue replicants."}

    with patch("services.tmdb.requests.get", return_value=mock_resp):
        response = client.get("/api/maker-tools/tmdb/overview?tmdb_id=78&media_type=movie")

    assert response.headers["cache-control"] == "public, max-age=86400"


def test_tmdb_overview_is_blank_when_tmdb_has_none(client, test_db):
    _seed_tmdb_key(test_db)
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {}

    with patch("services.tmdb.requests.get", return_value=mock_resp):
        response = client.get("/api/maker-tools/tmdb/overview?tmdb_id=78&media_type=tv")

    assert response.status_code == 200
    assert response.json()["overview"] == ""


def test_tmdb_overview_rejects_an_unknown_media_type(client, test_db):
    _seed_tmdb_key(test_db)
    response = client.get("/api/maker-tools/tmdb/overview?tmdb_id=78&media_type=person")
    assert response.status_code == 400


def test_tmdb_overview_no_api_key_returns_400(client):
    response = client.get("/api/maker-tools/tmdb/overview?tmdb_id=78&media_type=movie")
    assert response.status_code == 400


def test_tmdb_tv_details_no_api_key_returns_400(client):
    response = client.get("/api/maker-tools/tv-details?tmdb_id=1396")
    assert response.status_code == 400


def test_tmdb_tv_details_tmdb_error_returns_502(client, test_db):
    _seed_tmdb_key(test_db)
    mock_resp = MagicMock()
    mock_resp.status_code = 404
    mock_resp.raise_for_status.side_effect = requests.HTTPError("404 Error")  # as the requests library does

    with patch("services.tmdb.requests.get", return_value=mock_resp):
        response = client.get("/api/maker-tools/tv-details?tmdb_id=99999")

    assert response.status_code == 502


# --- season source: TheTVDB wins when available, TMDB is the fallback -------------------
# Sonarr's metadata comes from TVDB, so its season list is what the user's library reflects.

def _tmdb_details_response():
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = _FAKE_TV_DETAILS
    return mock_resp


def _seed_tvdb_key(test_db):
    test_db.add(Setting(key="tvdb_api_key", value="tvdb-key"))
    test_db.commit()


def test_tv_details_uses_tmdb_seasons_when_tvdb_is_not_configured(client, test_db):
    _seed_tmdb_key(test_db)
    with patch("services.tmdb.requests.get", return_value=_tmdb_details_response()):
        response = client.get("/api/maker-tools/tv-details?tmdb_id=1396&tvdb_id=81189")

    data = response.json()
    assert data["season_source"] == "tmdb"
    assert data["season_count"] == 2


def test_tv_details_prefers_tvdb_seasons_when_configured(client, test_db):
    _seed_tmdb_key(test_db)
    _seed_tvdb_key(test_db)
    tvdb_rows = [
        {"id": 10, "number": 0, "name": "", "image": "", "year": None, "episode_count": 3},
        {"id": 11, "number": 1, "name": "", "image": "https://artworks.thetvdb.com/s1.jpg", "year": "2020", "episode_count": None},
        {"id": 12, "number": 2, "name": "", "image": "", "year": "2021", "episode_count": None},
        {"id": 13, "number": 3, "name": "", "image": "", "year": "2022", "episode_count": None},
    ]
    with patch("services.tmdb.requests.get", return_value=_tmdb_details_response()), \
         patch("services.tvdb.fetch_series_seasons", return_value=tvdb_rows):
        response = client.get("/api/maker-tools/tv-details?tmdb_id=1396&tvdb_id=81189")

    data = response.json()
    assert data["season_source"] == "tvdb"
    # TVDB says 3 real seasons where TMDB said 2 — that disagreement is the whole point.
    assert data["season_count"] == 3
    assert [s["season_number"] for s in data["seasons"]] == [0, 1, 2, 3]
    # TVDB leaves season names blank, so the API supplies display names.
    assert data["seasons"][0]["name"] == "Specials"
    assert data["seasons"][1]["name"] == "Season 1"
    # Series type stays TMDB-only — TVDB has no Miniseries equivalent.
    assert data["series_type"] == "Miniseries"
    # Both lists ship regardless of which one won, so the gallery's season picker can follow
    # whichever source's images are being browsed.
    assert [s["season_number"] for s in data["tvdb_seasons"]] == [0, 1, 2, 3]
    assert [s["season_number"] for s in data["tmdb_seasons"]] == [0, 1, 2]


def test_tv_details_always_returns_the_tmdb_season_list(client, test_db):
    """TMDB can list a season TVDB doesn't (an airing show, usually). Browsing TMDB images must
    still reach those seasons, so its list is never replaced by TVDB's."""
    _seed_tmdb_key(test_db)
    _seed_tvdb_key(test_db)
    with patch("services.tmdb.requests.get", return_value=_tmdb_details_response()), \
         patch("services.tvdb.fetch_series_seasons",
               return_value=[{"id": 11, "number": 1, "name": "", "image": "", "year": None, "episode_count": None}]):
        response = client.get("/api/maker-tools/tv-details?tmdb_id=1396&tvdb_id=81189")

    data = response.json()
    assert data["season_source"] == "tvdb"
    assert [s["season_number"] for s in data["tvdb_seasons"]] == [1]
    # TMDB's season 2 survives even though TVDB has never heard of it.
    assert [s["season_number"] for s in data["tmdb_seasons"]] == [0, 1, 2]


def test_tv_details_leaves_tvdb_seasons_empty_without_tvdb(client, test_db):
    _seed_tmdb_key(test_db)
    with patch("services.tmdb.requests.get", return_value=_tmdb_details_response()):
        response = client.get("/api/maker-tools/tv-details?tmdb_id=1396")

    data = response.json()
    assert data["tvdb_seasons"] == []
    assert [s["season_number"] for s in data["tmdb_seasons"]] == [0, 1, 2]


# --- empty Specials ----------------------------------------------------------------------
# TheTVDB lists a Specials season for every series even when it holds no episodes. Each list is
# judged by its OWN source's count — TheTVDB is authoritative for shows and carries specials TMDB
# doesn't list (The Witcher's TVDB season 0 has 9 episodes; TMDB lists none at all).

def _tmdb_details(seasons, number_of_seasons=2):
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {
        "number_of_seasons": number_of_seasons,
        "type": "Scripted",
        "seasons": seasons,
    }
    return mock_resp


_S1 = {"season_number": 1, "name": "Season 1", "episode_count": 10, "air_date": "2020-06-01", "poster_path": ""}
_EMPTY_S0 = {"season_number": 0, "name": "Specials", "episode_count": 0, "air_date": None, "poster_path": ""}


def _tvdb_rows(specials_episodes):
    """TVDB season rows; specials_episodes None = the lookup couldn't determine a count."""
    return [
        {"id": 10, "number": 0, "name": "", "image": "", "year": None,
         "episode_count": specials_episodes},
        {"id": 11, "number": 1, "name": "", "image": "", "year": "2020", "episode_count": None},
    ]


def test_tvdb_specials_kept_when_tmdb_lists_none(client, test_db):
    """The Witcher's case: TheTVDB has real special episodes, TMDB lists no Specials season.
    TMDB's silence must not hide a season the user's library actually has."""
    _seed_tmdb_key(test_db)
    _seed_tvdb_key(test_db)
    with patch("services.tmdb.requests.get", return_value=_tmdb_details([_S1])), \
         patch("services.tvdb.fetch_series_seasons", return_value=_tvdb_rows(9)):
        response = client.get("/api/maker-tools/tv-details?tmdb_id=1396&tvdb_id=81189")

    assert [s["season_number"] for s in response.json()["seasons"]] == [0, 1]


def test_tvdb_specials_dropped_when_tvdb_itself_reports_none(client, test_db):
    _seed_tmdb_key(test_db)
    _seed_tvdb_key(test_db)
    with patch("services.tmdb.requests.get", return_value=_tmdb_details([_S1])), \
         patch("services.tvdb.fetch_series_seasons", return_value=_tvdb_rows(0)):
        response = client.get("/api/maker-tools/tv-details?tmdb_id=1396&tvdb_id=81189")

    data = response.json()
    assert [s["season_number"] for s in data["seasons"]] == [1]
    assert [s["season_number"] for s in data["tvdb_seasons"]] == [1]


def test_tvdb_specials_kept_when_the_count_is_unknown(client, test_db):
    """A failed episode lookup must not hide a season — showing a stray badge is the lesser harm."""
    _seed_tmdb_key(test_db)
    _seed_tvdb_key(test_db)
    with patch("services.tmdb.requests.get", return_value=_tmdb_details([_S1])), \
         patch("services.tvdb.fetch_series_seasons", return_value=_tvdb_rows(None)):
        response = client.get("/api/maker-tools/tv-details?tmdb_id=1396&tvdb_id=81189")

    assert [s["season_number"] for s in response.json()["seasons"]] == [0, 1]


def test_tmdb_list_drops_its_own_empty_specials(client, test_db):
    """Each list is filtered by its own source, so TMDB's empty Specials goes from TMDB's list
    while TheTVDB's real one stays in TheTVDB's."""
    _seed_tmdb_key(test_db)
    _seed_tvdb_key(test_db)
    with patch("services.tmdb.requests.get", return_value=_tmdb_details([_EMPTY_S0, _S1])), \
         patch("services.tvdb.fetch_series_seasons", return_value=_tvdb_rows(9)):
        response = client.get("/api/maker-tools/tv-details?tmdb_id=1396&tvdb_id=81189")

    data = response.json()
    assert [s["season_number"] for s in data["tmdb_seasons"]] == [1]
    assert [s["season_number"] for s in data["tvdb_seasons"]] == [0, 1]


def test_dropping_specials_leaves_the_season_count_alone(client, test_db):
    """season_count already excludes specials, so the filter must not move it."""
    _seed_tmdb_key(test_db)
    _seed_tvdb_key(test_db)
    with patch("services.tmdb.requests.get", return_value=_tmdb_details([_S1])), \
         patch("services.tvdb.fetch_series_seasons", return_value=_tvdb_rows(0)):
        response = client.get("/api/maker-tools/tv-details?tmdb_id=1396&tvdb_id=81189")

    assert response.json()["season_count"] == 1


def test_tv_details_flags_an_undated_tvdb_season_without_hiding_it(client, test_db):
    """An announced-but-TBA season stays in the list and the count — has_air_date=False is the
    card's cue to color the badge edge, not a reason to drop anything."""
    _seed_tmdb_key(test_db)
    _seed_tvdb_key(test_db)
    rows = [
        {"id": 11, "number": 1, "name": "", "image": "", "year": "2020",
         "episode_count": 12, "dated_episode_count": 12},
        {"id": 12, "number": 2, "name": "", "image": "", "year": None,
         "episode_count": 1, "dated_episode_count": 0},
    ]
    with patch("services.tmdb.requests.get", return_value=_tmdb_details([_S1])), \
         patch("services.tvdb.fetch_series_seasons", return_value=rows):
        response = client.get("/api/maker-tools/tv-details?tmdb_id=1396&tvdb_id=81189")

    data = response.json()
    assert [s["season_number"] for s in data["tvdb_seasons"]] == [1, 2]
    assert [s["has_air_date"] for s in data["tvdb_seasons"]] == [True, False]
    assert data["season_count"] == 2


def test_tv_details_leaves_the_air_flag_unknown_without_episode_data(client, test_db):
    """A failed episode fetch must not paint a false green or red — unknown stays uncolored."""
    _seed_tmdb_key(test_db)
    _seed_tvdb_key(test_db)
    with patch("services.tmdb.requests.get", return_value=_tmdb_details([_S1])), \
         patch("services.tvdb.fetch_series_seasons", return_value=_tvdb_rows(None)):
        response = client.get("/api/maker-tools/tv-details?tmdb_id=1396&tvdb_id=81189")

    assert all(s["has_air_date"] is None for s in response.json()["tvdb_seasons"])


def test_tv_details_flags_tmdb_seasons_by_their_air_date(client, test_db):
    _seed_tmdb_key(test_db)
    undated = {"season_number": 2, "name": "Season 2", "episode_count": 0,
               "air_date": None, "poster_path": ""}
    with patch("services.tmdb.requests.get", return_value=_tmdb_details([_S1, undated])):
        response = client.get("/api/maker-tools/tv-details?tmdb_id=1396")

    assert [s["has_air_date"] for s in response.json()["tmdb_seasons"]] == [True, False]


def test_tv_details_ignores_tvdb_without_a_tvdb_id(client, test_db):
    _seed_tmdb_key(test_db)
    _seed_tvdb_key(test_db)
    with patch("services.tmdb.requests.get", return_value=_tmdb_details_response()), \
         patch("services.tvdb.fetch_series_seasons", side_effect=AssertionError("should not be called")):
        response = client.get("/api/maker-tools/tv-details?tmdb_id=1396")

    assert response.json()["season_source"] == "tmdb"


def test_tv_details_falls_back_to_tmdb_when_tvdb_errors(client, test_db):
    """A TVDB outage must not break the card — it just loses the accuracy upgrade."""
    _seed_tmdb_key(test_db)
    _seed_tvdb_key(test_db)
    import services.tvdb as tvdb_service

    with patch("services.tmdb.requests.get", return_value=_tmdb_details_response()), \
         patch("services.tvdb.fetch_series_seasons",
               side_effect=tvdb_service.TvdbError("TheTVDB is down")):
        response = client.get("/api/maker-tools/tv-details?tmdb_id=1396&tvdb_id=81189")

    assert response.status_code == 200
    assert response.json()["season_source"] == "tmdb"
    assert response.json()["season_count"] == 2


def test_tv_details_falls_back_when_tvdb_has_no_seasons(client, test_db):
    _seed_tmdb_key(test_db)
    _seed_tvdb_key(test_db)
    with patch("services.tmdb.requests.get", return_value=_tmdb_details_response()), \
         patch("services.tvdb.fetch_series_seasons", return_value=[]):
        response = client.get("/api/maker-tools/tv-details?tmdb_id=1396&tvdb_id=81189")

    assert response.json()["season_source"] == "tmdb"


# ---------------------------------------------------------------------------
# API: GET /api/maker-tools/tmdb/apple-storefront
# ---------------------------------------------------------------------------


def _apple_store(provider_id: int = 2, name: str = "Apple TV Store") -> dict:
    return {"provider_id": provider_id, "provider_name": name}


def _mock_tmdb_by_url(detail: dict, providers: dict):
    """requests.get side effect: the details URL returns ``detail``, the watch/providers URL ``providers``."""
    def _get(url, *args, **kwargs):
        resp = MagicMock()
        resp.status_code = 200
        resp.json.return_value = providers if url.endswith("/watch/providers") else detail
        return resp
    return _get


@pytest.fixture
def _apple_cache():
    apple_tv._cache.clear()
    yield
    apple_tv._cache.clear()


def test_apple_storefront_tv_prefers_english_stores_that_list_the_title(client, test_db, _apple_cache):
    _seed_tmdb_key(test_db)
    detail = {"origin_country": ["JP"]}
    providers = {"results": {
        "AU": {"buy": [_apple_store()]},
        "GB": {"rent": [_apple_store()]},
        "DE": {"flatrate": [_apple_store(350, "Apple TV")]},   # streaming only, not the store
        "FR": {"buy": [{"provider_id": 10, "provider_name": "Amazon Video"}]},
    }}

    with patch("services.apple_tv.requests.get", side_effect=_mock_tmdb_by_url(detail, providers)):
        response = client.get("/api/maker-tools/tmdb/apple-storefront?tmdb_id=92588&media_type=tv")

    assert response.status_code == 200
    # buy and rent both count; the Apple TV streaming service (350) does not; JP origin is skipped
    assert response.json() == {"storefront": "143444", "iso": "GB", "sold_in": ["GB", "AU"]}


def test_apple_storefront_movie_falls_back_to_the_origin_country(client, test_db, _apple_cache):
    _seed_tmdb_key(test_db)
    detail = {"production_countries": [{"iso_3166_1": "fr"}, {"iso_3166_1": "DE"}]}

    with patch("services.apple_tv.requests.get", side_effect=_mock_tmdb_by_url(detail, {"results": {}})):
        response = client.get("/api/maker-tools/tmdb/apple-storefront?tmdb_id=550&media_type=movie")

    assert response.status_code == 200
    assert response.json() == {"storefront": "143442", "iso": "FR", "sold_in": []}


def test_apple_storefront_non_movie_tv_is_the_us_store_without_a_call(client, test_db):
    with patch("services.apple_tv.requests.get") as mock_get:
        response = client.get("/api/maker-tools/tmdb/apple-storefront?tmdb_id=10&media_type=collection")
    assert response.status_code == 200
    assert response.json() == {"storefront": "143441", "iso": "US", "sold_in": []}
    mock_get.assert_not_called()


def test_apple_storefront_no_api_key_returns_400(client):
    response = client.get("/api/maker-tools/tmdb/apple-storefront?tmdb_id=1396&media_type=tv")
    assert response.status_code == 400


# ---------------------------------------------------------------------------
# API: GET /api/maker-tools/apple/images, /apple/season-images
# ---------------------------------------------------------------------------

_APPLE_TMPL = "https://is1-ssl.mzstatic.com/image/thumb/abc/pr_source.jpg/{w}x{h}.{f}"


def _apple_show():
    return {"id": "umc.cmc.1", "type": "Show", "title": "DECA-DENCE", "images": {
        "coverArt": {"url": _APPLE_TMPL, "width": 3000, "height": 3000},
        "previewFrame": {"url": _APPLE_TMPL, "width": 3840, "height": 2160},
        "fullColorContentLogo": {"url": _APPLE_TMPL, "width": 4315, "height": 878},
    }}


def _apple_found(iso="GB"):
    return apple_tv.Found(item=_apple_show(), iso=iso, storefront=apple_tv.STOREFRONTS[iso])


def test_apple_images_is_refused_when_turned_off(client, test_db):
    test_db.add(Setting(key="apple_artwork_enabled", value="false"))
    test_db.commit()
    response = client.get("/api/maker-tools/apple/images", params={"media_type": "tv", "title": "Deca-Dence"})
    assert response.status_code == 400
    assert "turned off" in response.json()["detail"]


def test_apple_images_rejects_an_unknown_media_type(client):
    response = client.get("/api/maker-tools/apple/images", params={"media_type": "person", "title": "x"})
    assert response.status_code == 400


def test_apple_images_returns_empty_for_collections_without_a_search(client, monkeypatch):
    monkeypatch.setattr(apple_tv, "fetch_artwork", lambda **k: (_ for _ in ()).throw(AssertionError("no search")))
    response = client.get("/api/maker-tools/apple/images", params={"media_type": "collection", "title": "Alien Collection"})
    assert response.status_code == 200
    assert response.json() == {"posters": [], "backdrops": [], "logos": [], "season_posters": None}


def test_apple_images_returns_empty_when_no_store_lists_the_title(client, monkeypatch):
    monkeypatch.setattr(apple_tv, "fetch_artwork", lambda **k: None)
    response = client.get("/api/maker-tools/apple/images", params={"media_type": "tv", "title": "BNA", "year": 2020})
    assert response.status_code == 200
    assert response.json() == {"posters": [], "backdrops": [], "logos": [], "season_posters": []}


def test_apple_images_maps_a_listing_into_the_gallery_shape(client, monkeypatch):
    monkeypatch.setattr(apple_tv, "fetch_seasons", lambda item_id, storefront: [])
    seen = {}

    def fake_fetch(**kwargs):
        seen.update(kwargs)
        return _apple_found("GB")

    monkeypatch.setattr(apple_tv, "fetch_artwork", fake_fetch)
    # No TMDB key seeded, so the plan is the bare US default and no TMDB call is made.
    response = client.get("/api/maker-tools/apple/images",
                          params={"media_type": "tv", "title": "Deca-Dence", "year": 2020, "tmdb_id": 92588})
    assert response.status_code == 200, response.text
    assert seen["media_type"] == "tv" and seen["title"] == "Deca-Dence" and seen["year"] == 2020
    assert seen["plan"].search_order == [("US", "143441")]
    data = response.json()
    # A show's square cover art sits with the posters in the gallery.
    assert [(p["width"], p["height"], p["language"]) for p in data["posters"]] == [(3000, 3000, "en")]
    assert data["posters"][0]["url_thumb"].endswith("/400x400.jpg")
    assert [(b["width"], b["language"]) for b in data["backdrops"]] == [(3840, None)]
    assert data["logos"][0]["url_full"].endswith("/4315x878.png")

    # Found in a German store: cover art carries German and drops under the default preference,
    # logos come from the English listing and stay.
    monkeypatch.setattr(apple_tv, "fetch_artwork", lambda **k: _apple_found("DE"))
    response = client.get("/api/maker-tools/apple/images", params={"media_type": "tv", "title": "Deca-Dence"})
    assert response.json()["posters"] == [] and [l["language"] for l in response.json()["logos"]] == ["en"]

    # A named language asks the product page in that language, regioned to the store.
    seen = {}
    german = "https://is1-ssl.mzstatic.com/image/thumb/de-logo/{w}x{h}.{f}"
    monkeypatch.setattr(apple_tv, "fetch_product_view", lambda item_id, storefront, locale="en-US": (
        seen.update(locale=locale) or {"content": {"images": {"fullColorContentLogo": {"url": german, "width": 4000, "height": 900}}}}))
    response = client.get("/api/maker-tools/apple/images", params={"media_type": "tv", "title": "Deca-Dence", "language": "de"})
    assert seen["locale"] == "de-DE"
    assert [(l["language"], l["width"]) for l in response.json()["logos"]] == [("de", 4000)]


def test_apple_images_reports_the_seasons_with_art(client, monkeypatch):
    """A show's product page lists its seasons with their art; the gallery gates its Seasons tab
    and chips on which ones have any."""
    monkeypatch.setattr(apple_tv, "fetch_artwork", lambda **k: _apple_found("GB"))
    seen = {}
    monkeypatch.setattr(apple_tv, "fetch_seasons", lambda item_id, storefront: seen.update(item_id=item_id, storefront=storefront) or [
        {"type": "Season", "seasonNumber": 1, "images": {"coverArt": {"url": _APPLE_TMPL, "width": 3000, "height": 3000}}},
        {"type": "Season", "seasonNumber": 2, "images": {}},
    ])
    response = client.get("/api/maker-tools/apple/images", params={"media_type": "tv", "title": "Deca-Dence"})
    assert response.status_code == 200, response.text
    assert seen == {"item_id": "umc.cmc.1", "storefront": apple_tv.STOREFRONTS["GB"]}
    assert response.json()["season_posters"] == [1]

    # A failed product page leaves the hint unknown rather than failing the show's own art.
    def boom(item_id, storefront):
        raise apple_tv.AppleTvError("Apple TV product page failed (HTTP 503).")

    monkeypatch.setattr(apple_tv, "fetch_seasons", boom)
    response = client.get("/api/maker-tools/apple/images", params={"media_type": "tv", "title": "Deca-Dence"})
    assert response.status_code == 200
    assert len(response.json()["posters"]) == 1 and response.json()["season_posters"] is None

    # Movies have no seasons to ask about.
    monkeypatch.setattr(apple_tv, "fetch_seasons",
                        lambda item_id, storefront: (_ for _ in ()).throw(AssertionError("no season lookup for a movie")))
    monkeypatch.setattr(apple_tv, "fetch_artwork", lambda **k: apple_tv.Found(
        item={**_apple_show(), "type": "Movie"}, iso="GB", storefront=apple_tv.STOREFRONTS["GB"]))
    response = client.get("/api/maker-tools/apple/images", params={"media_type": "movie", "title": "Deca-Dence"})
    assert response.status_code == 200 and response.json()["season_posters"] is None


def test_apple_images_maps_apple_failures_to_http_errors(client, monkeypatch):
    def boom(**kwargs):
        raise apple_tv.AppleTvError("Apple TV search failed (HTTP 503).")
    monkeypatch.setattr(apple_tv, "fetch_artwork", boom)
    response = client.get("/api/maker-tools/apple/images", params={"media_type": "movie", "title": "Alien"})
    assert response.status_code == 502
    assert "HTTP 503" in response.json()["detail"]


def test_apple_season_images_pick_one_seasons_cover(client, monkeypatch):
    seen = {}
    monkeypatch.setattr(apple_tv, "fetch_artwork", lambda **k: _apple_found("GB"))

    def fake_seasons(item_id, storefront):
        seen.update(item_id=item_id, storefront=storefront)
        return [{"type": "Season", "seasonNumber": 2,
                 "images": {"coverArt": {"url": _APPLE_TMPL, "width": 3000, "height": 3000}}}]

    monkeypatch.setattr(apple_tv, "fetch_seasons", fake_seasons)
    response = client.get("/api/maker-tools/apple/season-images",
                          params={"title": "Deca-Dence", "season_number": 2, "year": 2020})
    assert response.status_code == 200, response.text
    assert seen == {"item_id": "umc.cmc.1", "storefront": "143444"}
    assert [p["width"] for p in response.json()["posters"]] == [3000]
    assert response.json()["backdrops"] == [] and response.json()["logos"] == []

    response = client.get("/api/maker-tools/apple/season-images", params={"title": "Deca-Dence", "season_number": 3})
    assert response.json()["posters"] == []


# ---------------------------------------------------------------------------
# API: GET /api/maker-tools/tmdb/season-images
# ---------------------------------------------------------------------------

_FAKE_SEASON_IMAGES = {
    "posters": [
        {"file_path": "/s1p1.jpg", "width": 1000, "height": 1500, "iso_639_1": "en", "vote_average": 8.0},
        {"file_path": "/s1p2.jpg", "width": 1000, "height": 1500, "iso_639_1": None, "vote_average": 9.5},
    ],
}


def test_tmdb_season_images_returns_posters_only(client, test_db):
    _seed_tmdb_key(test_db)
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = _FAKE_SEASON_IMAGES

    with patch("services.tmdb.requests.get", return_value=mock_resp):
        response = client.get("/api/maker-tools/tmdb/season-images?tmdb_id=1396&season_number=1&language=en%2Btextless")

    assert response.status_code == 200
    data = response.json()
    # Textless sorts first
    assert data["posters"][0]["language"] is None
    assert len(data["posters"]) == 2
    assert data["backdrops"] == []
    assert data["logos"] == []


def test_tmdb_season_images_calls_correct_url(client, test_db):
    _seed_tmdb_key(test_db)
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {"posters": []}

    with patch("services.tmdb.requests.get", return_value=mock_resp) as mock_get:
        client.get("/api/maker-tools/tmdb/season-images?tmdb_id=1396&season_number=3&language=ja")

    call_url = mock_get.call_args[0][0]
    assert "/tv/1396/season/3/images" in call_url
    assert mock_get.call_args[1]["params"]["include_image_language"] == "ja"


def test_tmdb_season_images_no_api_key_returns_400(client):
    response = client.get("/api/maker-tools/tmdb/season-images?tmdb_id=1&season_number=1")
    assert response.status_code == 400


def test_tmdb_season_images_tmdb_401_returns_400(client, test_db):
    _seed_tmdb_key(test_db)
    mock_resp = MagicMock()
    mock_resp.status_code = 401
    mock_resp.raise_for_status.side_effect = requests.HTTPError("401 Error")  # as the requests library does

    with patch("services.tmdb.requests.get", return_value=mock_resp):
        response = client.get("/api/maker-tools/tmdb/season-images?tmdb_id=1&season_number=1")

    assert response.status_code == 400


# ---------------------------------------------------------------------------
# API: GET /api/maker-tools/tv-details — shows TMDB doesn't carry
# ---------------------------------------------------------------------------


def _season(number, name=None):
    from api.maker_images import TmdbSeasonInfo
    return TmdbSeasonInfo(season_number=number, name=name or f"Season {number}", episode_count=10,
                          air_date="2011", poster_url=None, has_air_date=True)


def test_tv_details_serves_tvdb_only_show_without_tmdb_id(client):
    with patch("api.maker_images._tvdb_season_list", return_value=[_season(0, "Specials"), _season(1), _season(2)]), \
         patch("services.maker_tmdb.fetch_json") as tmdb:
        response = client.get("/api/maker-tools/tv-details", params={"tvdb_id": 83294})

    assert response.status_code == 200
    data = response.json()
    assert data["season_source"] == "tvdb"
    assert data["season_count"] == 2
    assert [s["season_number"] for s in data["seasons"]] == [0, 1, 2]
    assert data["tmdb_seasons"] == []
    assert data["series_type"] is None
    assert data["tmdb_found"] is False
    tmdb.assert_not_called()


def test_tv_details_falls_back_to_tvdb_when_tmdb_id_is_not_a_tv_entry(client):
    # TheTVDB's remote id for P90X2 points at a TMDB *movie*; /tv/<id> is a 404 there.
    from services.maker_tmdb import TmdbUpstreamError

    with patch("services.tmdb.saved_key", return_value="key"), \
         patch("services.maker_tmdb.fetch_json", side_effect=TmdbUpstreamError("not found", status=404)), \
         patch("api.maker_images._tvdb_season_list", return_value=[_season(1), _season(2), _season(3)]):
        response = client.get("/api/maker-tools/tv-details", params={"tmdb_id": 498801, "tvdb_id": 394871})

    assert response.status_code == 200
    data = response.json()
    assert data["season_source"] == "tvdb"
    assert data["season_count"] == 3
    assert data["tmdb_seasons"] == []
    assert data["tmdb_found"] is False


def test_tv_details_dead_tmdb_id_without_tvdb_still_errors(client):
    from services.maker_tmdb import TmdbUpstreamError

    with patch("services.tmdb.saved_key", return_value="key"), \
         patch("services.maker_tmdb.fetch_json", side_effect=TmdbUpstreamError("not found", status=404)):
        response = client.get("/api/maker-tools/tv-details", params={"tmdb_id": 498801})

    assert response.status_code == 502


def test_tv_details_tvdb_only_show_with_nothing_on_tvdb_is_404(client):
    with patch("api.maker_images._tvdb_season_list", return_value=None):
        response = client.get("/api/maker-tools/tv-details", params={"tvdb_id": 83294})

    assert response.status_code == 404


def test_tv_details_requires_some_id(client):
    response = client.get("/api/maker-tools/tv-details")
    assert response.status_code == 400


# ---------------------------------------------------------------- the address a full TMDB image is read at


def test_tmdb_image_proxy_serves_the_full_image(client, test_db):
    _seed_tmdb_key(test_db)
    image = MagicMock(status_code=200, headers={"content-type": "image/jpeg"})
    image.iter_content.return_value = [b"jpg"]

    with patch("api.maker_images.requests.get", return_value=image) as get:
        response = client.get("/api/maker-tools/tmdb/image-proxy", params={"path": "/abc.jpg"})

    assert response.status_code == 200 and response.content == b"jpg"
    assert get.call_args[0] == ("https://image.tmdb.org/t/p/original/abc.jpg",)


def test_tmdb_image_proxy_offers_the_image_as_a_file_to_save(client, test_db):
    _seed_tmdb_key(test_db)
    image = MagicMock(status_code=200, headers={"content-type": "image/png"})
    image.iter_content.return_value = [b"png"]

    with patch("api.maker_images.requests.get", return_value=image):
        response = client.get("/api/maker-tools/tmdb/image-proxy", params={"path": "/abc.png"})

    assert response.headers["content-disposition"] == 'attachment; filename="abc.png"'
    assert response.headers["content-type"] == "image/png"


# ---------------------------------------------------------------- the key the Apple storefronts are planned with


def test_the_apple_storefronts_are_planned_with_the_saved_tmdb_key(test_db, monkeypatch):
    _seed_tmdb_key(test_db, "  apple-key\n")
    seen = []

    def hints(tmdb_id, media_type, key):
        seen.append((tmdb_id, media_type, key))
        return ["JP"], ["US"]

    monkeypatch.setattr(apple_tv, "storefront_hints", hints)
    monkeypatch.setattr(apple_tv, "plan_storefronts", lambda store, origin: (store, origin))

    assert maker_images._apple_plan(test_db, "tv", 92588) == (["US"], ["JP"])
    assert seen == [(92588, "tv", "apple-key")]


# ---------------------------------------------------------------- what a failed TMDB read tells the page


def test_a_title_tmdb_does_not_have_is_told_as_missing(client, test_db):
    _seed_tmdb_key(test_db)
    missing = MagicMock()
    missing.status_code = 404
    missing.raise_for_status.side_effect = requests.HTTPError("404 Error")  # as the requests library does

    with patch("services.tmdb.requests.get", return_value=missing):
        response = client.get("/api/maker-tools/tmdb/overview?tmdb_id=999&media_type=movie")

    assert (response.status_code, response.json()["detail"]) == (502, "TMDB returned HTTP 404 loading overview. It is not on TMDB.")
