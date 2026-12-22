"""A file is matched by a TMDB id. One with only a TVDB or IMDb id waits in Pending, where its title
is given a TMDB id, settled by hand with the id it has, or ignored."""

import json
from datetime import datetime, timedelta, timezone

import pytest

from api.idarr import (
    IdarrPendingCandidatesRequest,
    IdarrPendingResolveRequest,
    _build_idarr_pending_items_payload,
    get_maker_idarr_pending_candidates,
    resolve_pending_matches,
)
from models.idarr import IdarrAssetCache, IdarrPendingMatch
from models.setting import Setting
from services import tmdb
from services.idarr_runner import IdarrRunner

SHOW = "Looney Tunes (1929) {tvdb-72514}.jpg"
PENDING = "pending::looneytunes::1929"
BY_TVDB = "show::tvdb=72514"
PICKED = {"id": 999001, "name": "Looney Tunes", "first_air_date": "1929-01-01"}


@pytest.fixture
def tmdb_says(monkeypatch):
    """Answers TMDB by path, and lists the paths asked. A search finds nothing; a path with no answer is a 404."""
    answers, asked = {}, []

    def get(*, path, api_key, params=None, allow_404=False, **_):
        asked.append(path)
        if path.startswith(("/search/", "/find/")):
            return {"results": [], "total_results": 0, "movie_results": [], "tv_results": []}
        return answers.get(path)

    monkeypatch.setattr(IdarrRunner, "_tmdb_get_json", staticmethod(get))
    return answers, asked


def _files(folder, *names):
    for name in names:
        (folder / name).write_bytes(b"x")


def _run(test_db, folder, **more):
    settings = {"source_dir": str(folder), "tmdb_api_key": "key", "dry_run": False, "frequency_days": 14, "tvdb_frequency": 14, "show_unmatched": True}
    result = IdarrRunner(test_db).run({**settings, **more})
    assert result.success
    test_db.expire_all()
    return result


def _pending(test_db) -> set:
    return {row.asset_key for row in test_db.query(IdarrPendingMatch)}


def _entries(test_db) -> dict:
    return {row.asset_key: row for row in test_db.query(IdarrAssetCache)}


def _names(folder) -> set:
    return {path.name for path in folder.iterdir() if path.is_file()}


def _settle(test_db, key=PENDING, **by):
    resolve_pending_matches(IdarrPendingResolveRequest(asset_key=key, sync_target_index=0, **by), test_db)
    test_db.expire_all()


def _due(test_db):
    """Every entry was last checked longer ago than the recheck days."""
    for row in test_db.query(IdarrAssetCache):
        row.last_checked_at = datetime.now(timezone.utc) - timedelta(days=15)
    test_db.commit()


@pytest.mark.parametrize("name, key, ids", [
    (SHOW, PENDING, (72514, None)),
    ("The Crossing (2017) {imdb-tt6878760}.jpg", "pending::thecrossing::2017", (None, "tt6878760")),
])
def test_a_file_with_only_a_tvdb_or_imdb_id_waits_in_pending(test_db, tmp_path, tmdb_says, name, key, ids):
    _files(tmp_path, name)

    result = _run(test_db, tmp_path)

    assert [item["source_path"] for item in result.unmatched_assets] == [str(tmp_path / name)]
    assert _pending(test_db) == {key}
    entry = _entries(test_db)[key]
    assert (entry.matched, entry.tmdb_id, entry.tvdb_id, entry.imdb_id) == (False, None, *ids)
    assert _names(tmp_path) == {name}


def test_a_titles_files_wait_under_one_entry_that_lists_them_all(test_db, tmp_path, tmdb_says):
    names = {SHOW, "Looney Tunes (1929) {tvdb-72514} - Season 1.jpg", "Looney Tunes (1929) {tvdb-72514} - Season 2.jpg"}
    _files(tmp_path, *names)

    result = _run(test_db, tmp_path)

    assert len(result.unmatched_assets) == 3
    assert _pending(test_db) == set(_entries(test_db)) == {PENDING}
    assert set(json.loads(_entries(test_db)[PENDING].payload_json)["current_filenames"]) == names


def test_a_waiting_titles_file_with_no_tag_is_still_named_by_the_id_its_title_has(test_db, tmp_path, tmdb_says):
    _files(tmp_path, SHOW, "Looney Tunes (1929) - Season 1.jpg")

    result = _run(test_db, tmp_path)

    assert len(result.unmatched_assets) == 2 and _pending(test_db) == {PENDING}
    assert _names(tmp_path) == {SHOW, "Looney Tunes (1929) {tvdb-72514} - Season 1.jpg"}
    assert set(json.loads(_entries(test_db)[PENDING].payload_json)["current_filenames"]) == _names(tmp_path)


def test_a_waiting_title_is_searched_for_again_only_when_its_recheck_is_due(test_db, tmp_path, tmdb_says):
    _answers, asked = tmdb_says
    _files(tmp_path, SHOW)
    _run(test_db, tmp_path)
    assert "/search/tv" in asked

    asked.clear()
    _run(test_db, tmp_path)
    assert asked == [] and _pending(test_db) == {PENDING}

    _due(test_db)
    _run(test_db, tmp_path)
    assert "/search/tv" in asked and _pending(test_db) == {PENDING}


def test_an_entry_from_before_that_went_by_a_tvdb_id_alone_becomes_a_waiting_one(test_db, tmp_path, tmdb_says):
    _files(tmp_path, SHOW)
    test_db.add(IdarrAssetCache(
        asset_key=BY_TVDB, title="Looney Tunes", year=1929, asset_type="show", matched=True, tvdb_id=72514,
        last_checked_at=datetime.now(timezone.utc), payload_json=json.dumps({"current_filenames": [SHOW], "original_filenames": [SHOW]}),
    ))
    test_db.commit()

    result = _run(test_db, tmp_path)

    assert len(result.unmatched_assets) == 1
    assert _pending(test_db) == set(_entries(test_db)) == {PENDING}
    assert _entries(test_db)[PENDING].tvdb_id == 72514


def test_files_whose_tmdb_id_tmdb_dropped_wait_in_pending_with_the_tag_taken_off(test_db, tmp_path, tmdb_says):
    _files(tmp_path, "Looney Tunes (1929) {tmdb-341615} {tvdb-72514}.jpg")

    result = _run(test_db, tmp_path)

    assert [item["match_reason"] for item in result.unmatched_assets] == ["tmdb_removed"]
    assert _pending(test_db) == {PENDING}
    assert _names(tmp_path) == {SHOW}


def test_a_tmdb_id_picked_by_hand_takes_the_title_out_of_pending(test_db, tmp_path, tmdb_says):
    answers, _asked = tmdb_says
    answers["/tv/999001"] = PICKED
    answers[tmdb.other_ids_path("tv", 999001)] = {"imdb_id": None, "tvdb_id": 72514}
    _files(tmp_path, SHOW)
    _run(test_db, tmp_path)

    _settle(test_db, action="resolve", tmdb_id=999001, tmdb_type="show")
    result = _run(test_db, tmp_path)

    assert result.unmatched_assets == [] and _pending(test_db) == set()
    assert _names(tmp_path) == {"Looney Tunes (1929) {tmdb-999001} {tvdb-72514}.jpg"}
    entry = _entries(test_db)["show::tmdb=999001"]
    assert (entry.matched, entry.tvdb_id) == (True, 72514)


@pytest.mark.parametrize("names, by, key", [
    ([SHOW], {"tvdb_id": 72514}, BY_TVDB),
    (["Tom and Jerry (1940) {imdb-tt39246012}.jpg", "Tom and Jerry (1940) {imdb-tt39246012} - Season 1955.jpg"], {"imdb_id": "tt39246012"}, "show::imdb=tt39246012"),
    (["Eugenie (1970) {imdb-tt0064494}.jpg"], {"imdb_id": "tt0064494"}, "movie::imdb=tt0064494"),
])
def test_a_title_settled_by_hand_with_the_id_it_has_stays_matched_as_the_type_its_files_are(test_db, tmp_path, tmdb_says, names, by, key):
    """No type is picked, as when the popup resolves with no TMDB id."""
    _files(tmp_path, *names)
    _run(test_db, tmp_path)

    _settle(test_db, key=next(iter(_pending(test_db))), action="resolve", **by)

    for _ in range(2):
        result = _run(test_db, tmp_path)
        assert result.unmatched_assets == [] and _pending(test_db) == set()
        assert {entry: row.matched for entry, row in _entries(test_db).items()} == {key: True}
    assert _names(tmp_path) == set(names)


def test_a_new_file_of_a_title_settled_that_way_is_matched_with_it(test_db, tmp_path, tmdb_says):
    _files(tmp_path, SHOW)
    _run(test_db, tmp_path)
    _settle(test_db, action="resolve", tvdb_id=72514)
    _run(test_db, tmp_path)

    _files(tmp_path, "Looney Tunes (1929) - Season 1.jpg")
    result = _run(test_db, tmp_path)

    assert result.unmatched_assets == [] and _pending(test_db) == set()
    assert _names(tmp_path) == {SHOW, "Looney Tunes (1929) {tvdb-72514} - Season 1.jpg"}
    assert set(_entries(test_db)) == {BY_TVDB}


def test_a_title_settled_by_hand_with_a_tmdb_id_waits_again_once_tmdb_drops_that_id(test_db, tmp_path, tmdb_says):
    answers, _asked = tmdb_says
    answers["/tv/999001"] = PICKED
    answers[tmdb.other_ids_path("tv", 999001)] = {"imdb_id": None, "tvdb_id": 72514}
    _files(tmp_path, SHOW)
    _run(test_db, tmp_path)
    _settle(test_db, action="resolve", tmdb_id=999001, tmdb_type="show")
    _run(test_db, tmp_path)
    assert _pending(test_db) == set()

    answers.clear()
    _due(test_db)
    result = _run(test_db, tmp_path)

    assert [item["match_reason"] for item in result.unmatched_assets] == ["tmdb_removed"]
    assert _pending(test_db) == {PENDING}
    assert _names(tmp_path) == {SHOW}


def test_an_ignored_title_leaves_pending_and_its_entry_goes(test_db, tmp_path, tmdb_says):
    _files(tmp_path, SHOW)
    _run(test_db, tmp_path)

    _settle(test_db, action="ignore")
    result = _run(test_db, tmp_path)

    assert result.unmatched_assets == [] and _pending(test_db) == set() and _entries(test_db) == {}
    assert _names(tmp_path) == {SHOW}


def test_a_lookup_that_fails_leaves_the_file_waiting(test_db, tmp_path, tmdb_says, monkeypatch):
    _files(tmp_path, SHOW)
    _run(test_db, tmp_path)
    _due(test_db)

    def fails(**_):
        raise RuntimeError("TMDB did not answer")

    monkeypatch.setattr(IdarrRunner, "_tmdb_search", staticmethod(fails))
    result = _run(test_db, tmp_path)

    assert len(result.unmatched_assets) == 1 and _pending(test_db) == {PENDING}


def test_a_quick_added_file_with_only_a_tvdb_id_is_held_back_as_pending(test_db, tmp_path, tmdb_says):
    _files(tmp_path, SHOW)

    result = _run(test_db, tmp_path, source_filenames=[SHOW])

    assert [(row["source_filename"], row["status"], row["asset_key"]) for row in result.details["targeted_outcomes"]] == [(SHOW, "pending", PENDING)]


@pytest.mark.parametrize("payload, settled", [
    ({"resolved_manually": True, "resolution_history": [{"action": "resolve", "tmdb_id": None, "tvdb_id": 72514}]}, True),
    ({"resolved_manually": True, "resolution_history": [{"action": "resolve", "tmdb_id": 999001, "tvdb_id": 72514}]}, False),
    # the last time it was settled decides
    ({"resolved_manually": True, "resolution_history": [{"action": "resolve", "tmdb_id": 999001}, {"action": "resolve", "tmdb_id": None, "tvdb_id": 72514}]}, False),
    ({"resolved_manually": True, "resolution_history": [{"action": "resolve", "tmdb_id": None, "imdb_id": "tt1"}, {"action": "resolve", "tmdb_id": 999001}]}, True),
    ({"resolution_history": [{"action": "resolve", "tmdb_id": None, "tvdb_id": 72514}]}, False),
    ({"resolved_manually": True}, False),
    ({}, False),
])
def test_only_a_title_last_settled_by_hand_without_a_tmdb_id_counts_as_settled_without_one(payload, settled):
    assert IdarrRunner._settled_without_tmdb(payload) is settled


SEASONS = ["Tom and Jerry (1940) {imdb-tt39246012}.jpg", "Tom and Jerry (1940) {imdb-tt39246012} - Season 1955.jpg"]


@pytest.mark.parametrize("names, files_type, searched", [
    (SEASONS, "show", {"/search/tv"}),                      # season files: a show
    ([SHOW], "show", {"/search/tv"}),                       # a TVDB id: a show
    (["Eugenie (1970) {imdb-tt0064494}.jpg"], "movie", {"/search/movie", "/search/tv"}),  # a guess, so both are searched
])
def test_the_popup_is_told_the_files_type_and_searches_a_shows_candidates_as_tv_alone(test_db, tmp_path, tmdb_says, monkeypatch, names, files_type, searched):
    _files(tmp_path, *names)
    _run(test_db, tmp_path)
    key = next(iter(_pending(test_db)))
    listed, _total = _build_idarr_pending_items_payload(test_db)
    assert [(item["asset_key"], item["files_type"]) for item in listed] == [(key, files_type)]

    asked = []

    def read(path, params, **_):
        asked.append(path)
        return {"results": []}

    monkeypatch.setattr(tmdb, "read", read)
    test_db.add(Setting(key="tmdb_api_key", value="tmdb-key"))
    test_db.commit()
    waiting = listed[0]

    get_maker_idarr_pending_candidates(IdarrPendingCandidatesRequest(asset_key=key, title=waiting["title"], year=waiting["year"], type="pending", sync_target_index=0), test_db)

    assert set(asked) == searched
    assert _pending(test_db) == {key} and _entries(test_db)[key].asset_type == "pending"
