"""IDarr's check of a TMDB id a file already carries: the id stands while the title and year
fit, and also when TMDB renamed or re-dated the title but still lists one of the file's other ids for it."""

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from models.idarr import IdarrAssetCache
from services import tmdb
from services.idarr_runner import IdarrRunner

# What TMDB says today of the show the files call "Deceptions (1998)"
SHOW = {"id": 4184, "name": "La usurpadora", "first_air_date": "1998-02-09"}
SHOW_IDS = {"imdb_id": "tt0211878", "tvdb_id": 292186}
OTHER_IDS = tmdb.other_ids_path("tv", 4184)


@pytest.fixture
def tmdb_says(monkeypatch):
    """Answers TMDB by path, and lists the paths asked. A path with no answer is a 404."""
    answers, asked = {"/tv/4184": SHOW, OTHER_IDS: SHOW_IDS}, []

    def get(*, path, api_key, params, allow_404=False, **_):
        asked.append(path)
        return answers.get(path)

    monkeypatch.setattr(IdarrRunner, "_tmdb_get_json", staticmethod(get))
    return answers, asked


def _verify(title="Deceptions", year=1998, asset_type="show", tmdb_id=4184, **other_ids):
    return IdarrRunner._tmdb_verify_id(api_key="key", tmdb_id=tmdb_id, asset_type=asset_type, title=title, year=year, **other_ids)


def test_a_title_that_fits_stands_and_no_other_ids_are_asked_for(tmdb_says):
    _answers, asked = tmdb_says

    assert _verify(title="La Usurpadora", imdb_id="tt0211878", tvdb_id=292186) == (SHOW, "show", None)
    assert asked == ["/tv/4184"]


@pytest.mark.parametrize("other_ids", [
    {"imdb_id": "tt0211878", "tvdb_id": 292186},
    {"imdb_id": "tt0211878"},
    {"tvdb_id": 292186},
    {"imdb_id": "tt9999999", "tvdb_id": 292186},  # one is enough: TMDB changes the IMDb id it links, too
])
def test_an_id_tmdb_renamed_stands_when_tmdb_lists_one_of_the_files_other_ids_for_it(tmdb_says, other_ids):
    assert _verify(**other_ids) == (SHOW, "show", "other_ids")


@pytest.mark.parametrize("other_ids", [
    {"imdb_id": "tt0261847", "tvdb_id": 111},
    {"imdb_id": "tt0261847"},
    {"tvdb_id": 111},
])
def test_an_id_tmdb_lists_none_of_the_files_other_ids_for_is_dropped(tmdb_says, other_ids):
    assert _verify(**other_ids) == (None, None, "title_mismatch")


def test_a_file_with_no_other_ids_is_dropped_as_before_and_nothing_more_is_asked(tmdb_says):
    _answers, asked = tmdb_says

    assert _verify() == (None, None, "title_mismatch")
    assert OTHER_IDS not in asked


def test_a_title_tmdb_lists_no_other_ids_for_is_dropped(tmdb_says):
    answers, _asked = tmdb_says
    answers[OTHER_IDS] = {"imdb_id": None, "tvdb_id": None}

    assert _verify(imdb_id="tt0211878", tvdb_id=292186) == (None, None, "title_mismatch")


def test_a_year_tmdb_moved_keeps_the_id_the_same_way(tmdb_says):
    assert _verify(title="La usurpadora", year=1995) == (None, None, "title_mismatch")
    assert _verify(title="La usurpadora", year=1995, tvdb_id=292186) == (SHOW, "show", "other_ids")


def test_a_movie_is_checked_by_the_imdb_id_its_own_record_carries(tmdb_says):
    answers, asked = tmdb_says
    movie = {"id": 949, "title": "Heat", "release_date": "1995-12-15", "imdb_id": "tt0113277"}
    answers["/movie/949"] = movie

    assert _verify(title="Fuego contra fuego", year=1995, asset_type="movie", tmdb_id=949, imdb_id="tt0113277") == (movie, "movie", "other_ids")
    assert _verify(title="Fuego contra fuego", year=1995, asset_type="movie", tmdb_id=949, imdb_id="tt0000001") == (None, None, "title_mismatch")
    assert asked == ["/movie/949", "/movie/949", "/tv/949", "/collection/949"]


def test_an_id_that_is_only_some_other_movie_is_still_dropped(tmdb_says):
    """A show's id that TMDB has no show for, only a movie of another name with no IMDb id."""
    answers, _asked = tmdb_says
    answers["/movie/341615"] = {"id": 341615, "title": "Rescue Rangers Volume 3", "release_date": "2007-01-01", "imdb_id": ""}

    assert _verify(title="Looney Tunes", year=1929, tmdb_id=341615, imdb_id="tt0020450", tvdb_id=72514) == (None, None, "title_mismatch")


def test_an_id_tmdb_does_not_have_is_not_found(tmdb_says):
    assert _verify(tmdb_id=1, imdb_id="tt0211878") == (None, None, "not_found")


def _never(**about):
    raise AssertionError("an id that stands is not searched for")


def _poster_files():
    tags = "{tmdb-4184} {tvdb-292186} {imdb-tt0211878}"
    return [
        {"file_path": Path(f"/tmp/Deceptions (1998) {tags}{part}.jpg"), "title": "Deceptions", "year": 1998, "type": "show",
         "tmdb_id": 4184, "tvdb_id": 292186, "imdb_id": "tt0211878", "has_id": True}
        for part in ("", " - Season 1", " - Specials")
    ]


def test_files_of_a_show_tmdb_renamed_keep_their_ids_and_take_its_new_title(test_db, tmdb_says, monkeypatch):
    _answers, asked = tmdb_says
    monkeypatch.setattr(IdarrRunner, "_tmdb_search", staticmethod(_never))
    assets = _poster_files()

    IdarrRunner(test_db)._enrich_assets_with_tmdb(assets, "key", frequency_days=30, tvdb_frequency=7)

    for asset in assets:
        assert (asset["tmdb_id"], asset["tvdb_id"], asset["imdb_id"]) == (4184, 292186, "tt0211878")
        assert asset["new_title"] == "La usurpadora"
    assert asked.count("/tv/4184") == 1


def test_files_are_not_named_by_a_fresh_entry_of_another_tmdb_id_that_holds_their_tvdb_id(test_db, tmdb_says, monkeypatch):
    """What a wrong rename leaves behind: the special's entry, checked today, still holding the show's TVDB id."""
    test_db.add(IdarrAssetCache(
        asset_key="show::tmdb=132232", title="Beyond Deceptions", year=1998, asset_type="show", matched=True,
        tmdb_id=132232, tvdb_id=292186, imdb_id="tt0261847", last_checked_at=datetime.now(timezone.utc),
        payload_json=json.dumps({"canonical_title": "Beyond Deceptions", "canonical_year": 1998}),
    ))
    test_db.commit()
    monkeypatch.setattr(IdarrRunner, "_tmdb_search", staticmethod(_never))
    assets = _poster_files()

    IdarrRunner(test_db)._enrich_assets_with_tmdb(assets, "key", frequency_days=30, tvdb_frequency=7)

    for asset in assets:
        assert (asset["tmdb_id"], asset["tvdb_id"], asset["imdb_id"]) == (4184, 292186, "tt0211878")
        assert asset["new_title"] == "La usurpadora"
