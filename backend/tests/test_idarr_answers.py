"""What the IDarr settings, run, ignore list, cache and pending routes answer with, whole."""
import hashlib
import json
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

import pytest

import api.idarr as idarr_api
from models.idarr import IdarrAssetCache, IdarrPendingMatch, IdarrRun, build_idarr_scope_token
from models.job import Job
from models.setting import Setting
from test_idarr_endpoints import _fake_tmdb
from test_overlays_answers import _differences

_FRESH_CONFIG = {
    "sync_targets": [], "tmdb_api_key": "", "auto_rename_quick_add": True, "auto_upload_quick_add": False,
    "remove_non_image_files": False, "show_unmatched": False, "pending_matches": False, "skip_collections": False,
    "force_sync_after_run": False, "show_in_workflow": False, "limit": None, "frequency_days": 30, "recheck_limit": None,
    "tvdb_frequency": 7, "duplicates_retention_days": 0,
}
_WHEN = datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc)
_STAMP = "2026-01-01T00:00:00+00:00"


def _store(db, **settings):
    db.add_all([Setting(key=key, value=value if isinstance(value, str) else json.dumps(value)) for key, value in settings.items()])
    db.commit()


def _two_targets(db, first="/srv/posters", second="/srv/art"):
    """Two sync targets, each with its own scope; the tokens they go by."""
    _store(db, maker_tools_idarr_config={"sync_targets": [
        {"personal_drive_id": "drive-1", "source_dir": first, "scope_token": "one"},
        {"personal_drive_id": "drive-2", "source_dir": second, "scope_token": "two"},
    ]})
    return "one", "two"


def _job(db, status, message=""):
    job = Job(job_type="idarr", status=status, progress=0, message=message)
    db.add(job)
    db.commit()
    return job.id


def _cache(db, key, title, year=None, kind="movie", **more):
    db.add(IdarrAssetCache(asset_key=key, title=title, year=year, asset_type=kind, **{"matched": False, "payload_json": "{}", **more}))
    db.commit()


# ---------------------------------------------------------------- settings


def test_a_fresh_install_answers_the_default_settings(client):
    assert _differences(client.get("/api/idarr/").json(), _FRESH_CONFIG) == []


def test_saved_settings_are_read_back_tidied(client, test_db):
    saved = client.post("/api/idarr/", json={
        "sync_targets": [
            {"label": " Posters ", "personal_drive_id": " drive-1 ", "source_dir": " /srv/posters ", "scope_token": "kept"},
            {"personal_drive_id": "drive-2", "source_dir": "/srv/art", "is_asset_drive": True, "is_psd_drive": False},
            {"personal_drive_id": "", "source_dir": "/srv/psd", "is_psd_drive": True, "label": ""},
            {"personal_drive_id": "", "source_dir": "", "label": "no drive and no folder"},
        ],
        "tmdb_api_key": " key-from-the-page ",
        "auto_rename_quick_add": False, "auto_upload_quick_add": True, "remove_non_image_files": True, "show_unmatched": True,
        "pending_matches": True, "skip_collections": True, "force_sync_after_run": True, "show_in_workflow": True,
        "limit": 25, "frequency_days": 14, "recheck_limit": 200, "tvdb_frequency": 3, "duplicates_retention_days": 30,
    })
    assert saved.status_code == 200 and _differences(saved.json(), {"success": True}) == []

    assert _differences(client.get("/api/idarr/").json(), {
        "sync_targets": [
            {"personal_drive_id": "drive-1", "source_dir": "/srv/posters", "label": "Posters", "scope_token": "kept"},
            {"personal_drive_id": "drive-2", "source_dir": "/srv/art", "scope_token": build_idarr_scope_token(1, "/srv/art"), "is_asset_drive": True},
            {"personal_drive_id": "", "source_dir": "/srv/psd", "scope_token": build_idarr_scope_token(2, "/srv/psd"), "is_psd_drive": True},
        ],
        "tmdb_api_key": "", "auto_rename_quick_add": False, "auto_upload_quick_add": True, "remove_non_image_files": True,
        "show_unmatched": True, "pending_matches": True, "skip_collections": True, "force_sync_after_run": True, "show_in_workflow": True,
        "limit": 25, "frequency_days": 14, "recheck_limit": 200, "tvdb_frequency": 3, "duplicates_retention_days": 30,
    }) == []
    assert test_db.query(Setting).filter(Setting.key == "tmdb_api_key").one().value == "key-from-the-page"


def test_a_save_that_names_nothing_answers_the_defaults(client):
    assert client.post("/api/idarr/", json={}).json() == {"success": True}
    assert _differences(client.get("/api/idarr/").json(), _FRESH_CONFIG) == []


def test_stored_settings_with_odd_values_are_read_by_the_same_rules(client, test_db):
    _store(test_db, maker_tools_idarr_config={
        "sync_targets": [{"source_dir": "/srv/a", "is_asset_drive": 0, "label": None}, "not a target", {"label": "no drive and no folder"}],
        "limit": "12", "frequency_days": 0, "recheck_limit": 0, "tvdb_frequency": "x", "duplicates_retention_days": -1,
        "auto_rename_quick_add": "no", "show_unmatched": "yes", "pending_matches": 1, "tmdb_api_key": None, "something_else": 1,
    })
    assert _differences(client.get("/api/idarr/").json(), {
        **_FRESH_CONFIG,
        "sync_targets": [{"personal_drive_id": "", "source_dir": "/srv/a", "scope_token": build_idarr_scope_token(0, "/srv/a")}],
        "limit": 12, "auto_rename_quick_add": False, "show_unmatched": True, "pending_matches": True,
    }) == []


def test_stored_settings_that_cannot_be_read_answer_the_defaults(client, test_db):
    _store(test_db, maker_tools_idarr_config="{not json")
    assert _differences(client.get("/api/idarr/").json(), _FRESH_CONFIG) == []
    test_db.query(Setting).filter(Setting.key == "maker_tools_idarr_config").one().value = "[1, 2]"
    test_db.commit()
    assert _differences(client.get("/api/idarr/").json(), _FRESH_CONFIG) == []


# ---------------------------------------------------------------- the last run


def test_no_run_yet_answers_an_empty_object(client, test_db):
    assert client.get("/api/idarr/last-run", params={"sync_target_index": 0}).json() == {}
    _two_targets(test_db)
    assert client.get("/api/idarr/last-run", params={"sync_target_index": 1}).json() == {}


def test_the_last_run_needs_a_sync_target_that_is_there(client, test_db):
    missing = client.get("/api/idarr/last-run")
    assert missing.status_code == 422
    _two_targets(test_db)
    beyond = client.get("/api/idarr/last-run", params={"sync_target_index": 2})
    assert beyond.status_code == 400 and beyond.json() == {"detail": "sync_target_index must be between 0 and 1"}


def test_the_last_run_of_a_sync_target_is_answered_as_it_was_saved(client, test_db):
    one, two = _two_targets(test_db)
    stats = {"total_assets": 4, "elapsed": "0:07", "tmdb_enrichment": {"tmdb_api_calls": 3}, "pending_only": False}
    details = {"timestamp": "2026-12-01T10:00:00+00:00", "unmatched_items": [{"title": "Heat", "year": 1995}], "file_operations": [], "duplicate_log_csv": None}
    test_db.add_all([
        IdarrRun(success=True, scope_token=one, stats_json='{"total_assets": 1}', details_json="{}", warnings_json="[]", unmatched_count=9, completed_at=_WHEN - timedelta(days=2)),
        IdarrRun(success=True, scope_token=one, stats_json=json.dumps(stats), details_json=json.dumps(details), warnings_json='["one file was skipped"]', unmatched_count=3, completed_at=_WHEN),
        IdarrRun(success=True, scope_token=two, stats_json='{"total_assets": 2}', details_json="{}", warnings_json="[]", unmatched_count=0, completed_at=_WHEN + timedelta(days=1)),
        # A run from before sync targets had tokens counts for the target that reads the same folder
        IdarrRun(success=True, scope_token=None, source_dir="/srv/art", stats_json='{"total_assets": 7}', details_json="{}", warnings_json="[]", unmatched_count=1, completed_at=_WHEN + timedelta(days=2)),
    ])
    test_db.commit()

    assert _differences(client.get("/api/idarr/last-run", params={"sync_target_index": 0}).json(), {
        "completed_at": "2026-12-01T10:00:00+00:00", "stats": stats, "details": details, "warnings": ["one file was skipped"], "unmatched_count": 3,
    }) == []
    assert _differences(client.get("/api/idarr/last-run", params={"sync_target_index": 1}).json(), {
        "completed_at": "2026-12-03T10:00:00+00:00", "stats": {"total_assets": 7}, "details": {}, "warnings": [], "unmatched_count": 1,
    }) == []


def test_a_last_run_saved_with_nothing_or_with_other_shapes_answers_empty_parts(client, test_db):
    test_db.add(IdarrRun(success=False, stats_json=None, details_json=None, warnings_json=None, unmatched_count=0, completed_at=None))
    test_db.commit()
    empty = {"completed_at": None, "stats": {}, "details": {}, "warnings": [], "unmatched_count": 0}
    assert _differences(client.get("/api/idarr/last-run", params={"sync_target_index": 0}).json(), empty) == []

    run = test_db.query(IdarrRun).one()
    run.stats_json, run.details_json, run.warnings_json = "[1]", '"text"', '{"a": 1}'
    test_db.commit()
    assert _differences(client.get("/api/idarr/last-run", params={"sync_target_index": 0}).json(), empty) == []

    run.stats_json = "{not json"
    test_db.commit()
    assert client.get("/api/idarr/last-run", params={"sync_target_index": 0}).json() == {}


# ---------------------------------------------------------------- a quick add's result


def test_a_run_result_for_a_job_that_is_gone_says_unknown_and_finished(client):
    assert _differences(client.get("/api/idarr/run-result/4242").json(), {
        "job_id": 4242, "status": "unknown", "finished": True, "outcomes": [], "upload_job_id": None, "error": "",
    }) == []


def test_a_run_result_follows_the_job_until_it_ends(client, test_db):
    job_id = _job(test_db, "pending")
    waiting = {"job_id": job_id, "status": "pending", "finished": False, "outcomes": [], "upload_job_id": None, "error": ""}
    assert _differences(client.get(f"/api/idarr/run-result/{job_id}").json(), waiting) == []

    job = test_db.query(Job).filter(Job.id == job_id).one()
    for status, finished in (("running", False), ("completed", True), ("cancelled", True)):
        job.status = status
        test_db.commit()
        assert _differences(client.get(f"/api/idarr/run-result/{job_id}").json(), {**waiting, "status": status, "finished": finished}) == []

    job.status, job.message = "failed", "The sync folder is missing"
    test_db.commit()
    assert _differences(client.get(f"/api/idarr/run-result/{job_id}").json(), {
        **waiting, "status": "failed", "finished": True, "error": "The sync folder is missing",
    }) == []


def _outcome(name, status, reason="", **more):
    return {
        "source_filename": name, "final_filename": name, "relative_path": name, "title": "Heat", "year": 1995,
        "asset_key": "", "status": status, "reason": reason, "uploaded": False, **more,
    }


def test_a_run_result_lists_each_files_outcome_as_the_run_saved_it(client, test_db):
    job_id = _job(test_db, "completed", "IDarr tool run complete")
    older_row = {key: value for key, value in _outcome("older.jpg", "ready").items() if key != "asset_key"}
    outcomes = [
        _outcome("a.jpg", "uploaded", uploaded=True, final_filename="Heat (1995) {tmdb-949}.jpg", relative_path="sub/Heat (1995) {tmdb-949}.jpg"),
        _outcome("b.jpg", "ready"),
        _outcome("c.jpg", "ignored", "ignored_title", uploaded=True),
        _outcome("d.jpg", "pending", "no_match", asset_key="pending::heat::1995::scope=one"),
        _outcome("e.jpg", "conflict", "target_exists"),
        _outcome("f.jpg", "upload_failed", "quota exceeded"),
        _outcome("g.jpg", "missing", "not_scanned", title="", year=None),
        older_row,
    ]
    test_db.add(IdarrRun(job_id=job_id, success=True, details_json=json.dumps({"targeted_outcomes": [*outcomes, "not a row", 7]}), unmatched_count=1))
    test_db.commit()
    assert _differences(client.get(f"/api/idarr/run-result/{job_id}").json(), {
        "job_id": job_id, "status": "completed", "finished": True, "outcomes": outcomes, "upload_job_id": None, "error": "",
    }) == []


def test_a_run_result_waits_for_the_upload_job_and_carries_its_failure(client, test_db):
    job_id = _job(test_db, "completed")
    upload_id = _job(test_db, "running")
    run = IdarrRun(job_id=job_id, success=True, details_json=json.dumps({"targeted_outcomes": [], "targeted_upload_job_id": upload_id}), unmatched_count=0)
    test_db.add(run)
    test_db.commit()
    answer = {"job_id": job_id, "status": "completed", "finished": False, "outcomes": [], "upload_job_id": upload_id, "error": ""}
    assert _differences(client.get(f"/api/idarr/run-result/{job_id}").json(), answer) == []

    upload = test_db.query(Job).filter(Job.id == upload_id).one()
    upload.status = "completed"
    test_db.commit()
    assert _differences(client.get(f"/api/idarr/run-result/{job_id}").json(), {**answer, "finished": True}) == []

    upload.status, upload.message = "failed", "The drive refused the upload"
    test_db.commit()
    assert _differences(client.get(f"/api/idarr/run-result/{job_id}").json(), {**answer, "finished": True, "error": "The drive refused the upload"}) == []

    # The run's own failure is the one told
    main = test_db.query(Job).filter(Job.id == job_id).one()
    main.status, main.message = "failed", "The run broke"
    test_db.commit()
    assert _differences(client.get(f"/api/idarr/run-result/{job_id}").json(), {**answer, "status": "failed", "finished": True, "error": "The run broke"}) == []

    # An upload job that is gone no longer holds the answer back; an id that is no number is not an upload job
    test_db.delete(upload)
    main.status = "completed"
    test_db.commit()
    assert _differences(client.get(f"/api/idarr/run-result/{job_id}").json(), {**answer, "finished": True}) == []
    run.details_json = json.dumps({"targeted_outcomes": "none", "targeted_upload_job_id": "7"})
    test_db.commit()
    assert _differences(client.get(f"/api/idarr/run-result/{job_id}").json(), {**answer, "finished": True, "upload_job_id": None}) == []


# ---------------------------------------------------------------- the ignore list


def _listed(client, index=0):
    return client.get("/api/idarr/ignored-titles", params={"sync_target_index": index}).json()


def test_an_empty_ignore_list(client):
    assert _differences(_listed(client), {"items": []}) == []


def test_adding_a_title_answers_its_key_and_lists_it(client):
    added = client.post("/api/idarr/ignored-titles/add", json={"title": " Heat ", "year": 1995, "type": "Movies", "sync_target_index": 0})
    assert added.status_code == 200 and _differences(added.json(), {"success": True, "asset_key": "movie::heat::1995"}) == []

    items = _listed(client)["items"]
    assert len(items) == 1 and datetime.fromisoformat(items[0]["created_at"]).tzinfo is not None
    assert _differences(items, [{"asset_key": "movie::heat::1995", "title": "Heat", "year": 1995, "type": "movie", "created_at": items[0]["created_at"]}]) == []


def test_adding_by_a_pending_cards_key_drops_the_part_that_names_one_file(client):
    added = client.post("/api/idarr/ignored-titles/add", json={
        "title": "Alien Collection", "type": "pending", "asset_key": "pending::aliencollection::::conflict=abc123", "sync_target_index": 0,
    })
    assert _differences(added.json(), {"success": True, "asset_key": "pending::aliencollection::"}) == []
    items = _listed(client)["items"]
    assert _differences(items, [{
        "asset_key": "pending::aliencollection::", "title": "Alien Collection", "year": None, "type": "collection", "created_at": items[0]["created_at"],
    }]) == []


def test_adding_needs_a_title_and_a_type(client):
    for body in ({"title": "  ", "type": "movie"}, {"title": "Heat", "type": " "}):
        refused = client.post("/api/idarr/ignored-titles/add", json={**body, "sync_target_index": 0})
        assert refused.status_code == 400 and refused.json() == {"detail": "title and type are required"}


def test_stored_entries_are_listed_by_title_with_their_id_keys_as_other_names(client, test_db):
    one, two = _two_targets(test_db)
    _store(test_db, maker_tools_idarr_ignored_titles=[
        {"asset_key": f"movie::tmdb=603::scope={one}", "title": "The Matrix", "year": 1999, "type": "movie", "created_at": _STAMP},
        {"asset_key": f"pending::bondcollection::::scope={one}", "title": "Bond Collection", "year": None, "type": "pending", "created_at": _STAMP},
        {"asset_key": f"show::dark::2017::scope={one}", "alias_keys": [f"show::tvdb=334824::scope={one}", " "], "title": "Dark", "year": 2017, "type": "show", "created_at": _STAMP},
        {"asset_key": f"movie::heat::1995::scope={two}", "title": "Heat", "year": 1995, "type": "movie", "created_at": _STAMP},
        {"asset_key": "", "title": "No key", "year": None, "type": "movie", "created_at": _STAMP},
        "not an entry",
    ])
    assert _differences(_listed(client, 0), {"items": [
        {"asset_key": f"movie::thematrix::1999::scope={one}", "alias_keys": [f"movie::tmdb=603::scope={one}"], "title": "The Matrix", "year": 1999, "type": "movie", "created_at": _STAMP},
        {"asset_key": f"pending::bondcollection::::scope={one}", "title": "Bond Collection", "year": None, "type": "collection", "created_at": _STAMP},
        {"asset_key": f"show::dark::2017::scope={one}", "alias_keys": [f"show::tvdb=334824::scope={one}"], "title": "Dark", "year": 2017, "type": "show", "created_at": _STAMP},
    ]}) == []
    assert _differences(_listed(client, 1), {"items": [
        {"asset_key": f"movie::heat::1995::scope={two}", "title": "Heat", "year": 1995, "type": "movie", "created_at": _STAMP},
    ]}) == []


def test_removing_a_title_says_whether_it_went_back_to_pending(client, test_db):
    _store(test_db, maker_tools_idarr_ignored_titles=[
        {"asset_key": "movie::heat::1995", "title": "Heat", "year": 1995, "type": "movie", "created_at": _STAMP},
        {"asset_key": "movie::alien::1979", "title": "Alien", "year": 1979, "type": "movie", "created_at": _STAMP},
        {"asset_key": "movie::ronin::1998", "title": "Ronin", "year": 1998, "type": "movie", "created_at": _STAMP},
    ])
    _cache(test_db, "movie::alien::1979", "Alien", 1979, tmdb_id=348, matched=True)
    _cache(test_db, "movie::ronin::1998", "Ronin", 1998)

    # No record of the title: it goes back to pending
    removed = client.post("/api/idarr/ignored-titles/remove", json={"title": "Heat", "year": 1995, "type": "movie", "sync_target_index": 0})
    assert removed.status_code == 200
    assert _differences(removed.json(), {"success": True, "asset_key": "movie::heat::1995", "restored_pending": True}) == []
    # A title that already has its ids does not
    by_key = client.post("/api/idarr/ignored-titles/remove", json={"title": "", "type": "", "asset_key": "movie::alien::1979", "sync_target_index": 0})
    assert _differences(by_key.json(), {"success": True, "asset_key": "movie::alien::1979", "restored_pending": False}) == []
    # A title on record without ids does
    unmatched = client.post("/api/idarr/ignored-titles/remove", json={"title": "Ronin", "year": 1998, "type": "movie", "sync_target_index": 0})
    assert _differences(unmatched.json(), {"success": True, "asset_key": "movie::ronin::1998", "restored_pending": True}) == []

    assert _listed(client) == {"items": []}
    assert sorted(row.asset_key for row in test_db.query(IdarrPendingMatch).all()) == ["movie::heat::1995", "movie::ronin::1998"]


def test_importing_titles_counts_what_was_asked_found_and_added(client, test_db):
    _cache(test_db, "movie::tmdb=949", "Heat", 1995, tmdb_id=949, matched=True)
    _store(test_db, maker_tools_idarr_ignored_titles=[
        {"asset_key": "collection::aliencollection::", "title": "Alien Collection", "year": None, "type": "collection", "created_at": _STAMP},
    ])
    imported = client.post("/api/idarr/ignored-titles/import", json={
        "titles": [" Heat (1995) ", "heat (1995)", "", "Alien Collection", "Ronin (1998)"], "sync_target_index": 0,
    })
    assert imported.status_code == 200
    assert _differences(imported.json(), {"success": True, "requested_titles": 3, "resolved_entries": 3, "added": 2, "total": 3}) == []

    items = _listed(client)["items"]
    stamps = {item["title"]: item["created_at"] for item in items}
    assert _differences(items, [
        {"asset_key": "collection::aliencollection::", "title": "Alien Collection", "year": None, "type": "collection", "created_at": _STAMP},
        {"asset_key": "movie::heat::1995", "alias_keys": ["movie::tmdb=949"], "title": "Heat", "year": 1995, "type": "movie", "created_at": stamps["Heat"]},
        {"asset_key": "movie::ronin::1998", "title": "Ronin", "year": 1998, "type": "movie", "created_at": stamps["Ronin"]},
    ]) == []

    nothing = client.post("/api/idarr/ignored-titles/import", json={"titles": [" ", ""], "sync_target_index": 0})
    assert nothing.status_code == 400 and nothing.json() == {"detail": "No ignored titles were provided"}


def test_replacing_the_list_counts_what_was_asked_and_what_is_left(client, test_db):
    _store(test_db, maker_tools_idarr_ignored_titles=[
        {"asset_key": "collection::aliencollection::", "title": "Alien Collection", "year": None, "type": "collection", "created_at": _STAMP},
        {"asset_key": "movie::heat::1995", "title": "Heat", "year": 1995, "type": "movie", "created_at": _STAMP},
    ])
    replaced = client.post("/api/idarr/ignored-titles/replace", json={"titles": ["Heat (1995)", "Bond Collection"], "sync_target_index": 0})
    assert replaced.status_code == 200
    assert _differences(replaced.json(), {"success": True, "requested_titles": 2, "resolved_entries": 2, "total": 2}) == []
    items = _listed(client)["items"]
    assert _differences(items, [
        {"asset_key": "movie::heat::1995", "title": "Heat", "year": 1995, "type": "movie", "created_at": _STAMP},
        {"asset_key": "collection::bondcollection::", "title": "Bond Collection", "year": None, "type": "collection", "created_at": items[1]["created_at"]},
    ]) == []

    emptied = client.post("/api/idarr/ignored-titles/replace", json={"titles": [], "sync_target_index": 0})
    assert _differences(emptied.json(), {"success": True, "requested_titles": 0, "resolved_entries": 0, "total": 0}) == []
    assert _listed(client) == {"items": []}


# ---------------------------------------------------------------- the cache


def _four_cache_rows(db):
    _cache(db, "movie::tmdb=949", "Heat", 1995, tmdb_id=949, imdb_id="tt0113277", matched=True, last_checked_at=datetime.now(timezone.utc))
    _cache(db, "show::tmdb=70523", "Dark", 2017, kind="show", tmdb_id=70523, tvdb_id=334824, matched=True, last_checked_at=datetime.now(timezone.utc) - timedelta(days=90))
    _cache(db, "movie::ronin::1998", "Ronin", 1998, last_checked_at=datetime.now(timezone.utc))
    _cache(db, "pending::alien::1979", "Alien", 1979, kind="pending")


def test_the_cache_counts(client, test_db):
    assert _differences(client.get("/api/idarr/cache/stats", params={"sync_target_index": 0}).json(), {"total": 0, "matched": 0, "unmatched": 0, "never_checked": 0}) == []
    _four_cache_rows(test_db)
    assert _differences(client.get("/api/idarr/cache/stats", params={"sync_target_index": 0}).json(), {"total": 4, "matched": 2, "unmatched": 2, "never_checked": 1}) == []


def _maintain(client, **body):
    return client.post("/api/idarr/cache/maintenance", json={"sync_target_index": 0, **body})


def test_cache_cleanups_answer_what_was_removed_and_what_is_left(client, test_db):
    _four_cache_rows(test_db)
    assert _differences(_maintain(client, action="purge_stale", days=30).json(), {
        "success": True, "action": "purge_stale", "deleted": 2, "remaining": 2, "purged_items": [],
    }) == []
    assert _differences(_maintain(client, action="prune_unmatched").json(), {
        "success": True, "action": "prune_unmatched", "deleted": 1, "remaining": 1, "purged_items": [],
    }) == []
    assert _differences(_maintain(client, action="clear_all").json(), {
        "success": True, "action": "clear_all", "deleted": 1, "remaining": 0, "purged_items": [],
    }) == []
    assert _differences(_maintain(client, action="clear_all").json(), {
        "success": True, "action": "clear_all", "deleted": 0, "remaining": 0, "purged_items": [],
    }) == []


def test_a_targeted_cleanup_lists_the_titles_it_removed(client, test_db):
    _four_cache_rows(test_db)
    _cache(test_db, "movie::heat::1995", "Heat", 1995)
    assert _differences(_maintain(client, action="prune_targeted", title=" HEAT ").json(), {
        "success": True, "action": "prune_targeted", "deleted": 2, "remaining": 3,
        "purged_items": [
            {"title": "Heat", "year": 1995, "asset_key": "movie::heat::1995", "tmdb_id": None, "tvdb_id": None, "imdb_id": None},
            {"title": "Heat", "year": 1995, "asset_key": "movie::tmdb=949", "tmdb_id": 949, "tvdb_id": None, "imdb_id": "tt0113277"},
        ],
    }) == []
    assert _differences(_maintain(client, action="prune_targeted", tvdb_id=334824, tmdb_id=70523).json(), {
        "success": True, "action": "prune_targeted", "deleted": 1, "remaining": 2,
        "purged_items": [{"title": "Dark", "year": 2017, "asset_key": "show::tmdb=70523", "tmdb_id": 70523, "tvdb_id": 334824, "imdb_id": None}],
    }) == []
    assert _differences(_maintain(client, action="prune_targeted", asset_key="nothing::like::this").json(), {
        "success": True, "action": "prune_targeted", "deleted": 0, "remaining": 2, "purged_items": [],
    }) == []


def test_cache_cleanups_refuse_what_they_cannot_do(client):
    days = _maintain(client, action="purge_stale", days=0)
    assert days.status_code == 400 and days.json() == {"detail": "days must be >= 1"}
    nothing = _maintain(client, action="prune_targeted")
    assert nothing.status_code == 400 and nothing.json() == {"detail": "Provide at least one criterion (title, asset_key, tmdb_id, tvdb_id, imdb_id)"}
    assert _maintain(client, action="something_else").status_code == 422
    missing = client.post("/api/idarr/cache/maintenance", json={"action": "clear_all"})
    assert missing.status_code == 422


def test_clearing_out_sync_targets_that_are_gone_counts_each_thing_removed(client, test_db):
    one, two = _two_targets(test_db)
    digest = hashlib.sha256(b"/srv/posters").hexdigest()[:16]
    _store(test_db, **{f"idarr_last_sync_{digest}": "kept", "idarr_last_sync_0123456789abcdef": "of a folder no target reads"})
    test_db.add_all([
        IdarrRun(success=True, scope_token=one, unmatched_count=0),
        IdarrRun(success=True, scope_token="gone", unmatched_count=0),
        IdarrRun(success=True, scope_token="gone", unmatched_count=0),
        IdarrRun(success=True, scope_token=None, source_dir="/srv/elsewhere", unmatched_count=0),
        IdarrRun(success=True, scope_token=None, source_dir="/srv/art", unmatched_count=0),
        IdarrPendingMatch(asset_key="pending::alien::1979::scope=older", title="Alien", year=1979, asset_type="pending"),
        IdarrPendingMatch(asset_key=f"pending::ronin::1998::scope={two}", title="Ronin", year=1998, asset_type="pending"),
    ])
    test_db.commit()
    _cache(test_db, "movie::tmdb=949::scope=gone", "Heat", 1995)
    _cache(test_db, "movie::tmdb=603::scope=gone", "The Matrix", 1999)
    _cache(test_db, "pending::alien::1979::scope=older", "Alien", 1979, kind="pending")
    _cache(test_db, f"movie::tmdb=949::scope={one}", "Heat", 1995)

    assert idarr_api._run_prune_orphaned_scopes(test_db) == idarr_api.GoneTargetsCleared(
        deleted=8, runs_deleted=3, cache_deleted=3, pending_deleted=1, settings_deleted=1, legacy_runs_deleted=1, orphaned_scopes=["gone", "older"],
    )
    assert idarr_api._run_prune_orphaned_scopes(test_db) == idarr_api.GoneTargetsCleared(
        deleted=0, runs_deleted=0, cache_deleted=0, pending_deleted=0, settings_deleted=0, legacy_runs_deleted=0, orphaned_scopes=[],
    )
    # The cleanup is no cache cleanup a call can ask for
    assert client.post("/api/idarr/cache/maintenance", json={"action": "prune_orphaned_scopes", "sync_target_index": 0}).status_code == 422


def test_saving_the_settings_clears_out_sync_targets_that_are_gone(client, test_db):
    _cache(test_db, "movie::tmdb=949::scope=kept", "Heat", 1995)
    _cache(test_db, "movie::tmdb=603::scope=gone", "The Matrix", 1999)

    saved = client.post("/api/idarr/", json={"sync_targets": [{"personal_drive_id": "drive-1", "source_dir": "/srv/posters", "scope_token": "kept"}]})

    assert saved.json() == {"success": True}
    assert [row.asset_key for row in test_db.query(IdarrAssetCache).all()] == ["movie::tmdb=949::scope=kept"]


# ---------------------------------------------------------------- taking the last run back


def _revert(client, **body):
    return client.post("/api/idarr/revert-latest", json={"sync_target_index": 0, **body})


def _run_with(db, operations, **more):
    run = IdarrRun(success=True, details_json=json.dumps({"file_operations": operations}), unmatched_count=0, completed_at=_WHEN, **more)
    db.add(run)
    db.commit()
    return run.id


def test_a_revert_refuses_when_there_is_nothing_to_take_back(client, test_db):
    none = _revert(client)
    assert none.status_code == 404 and none.json() == {"detail": "No IDarr run data available for revert"}
    _run_with(test_db, [])
    empty = _revert(client)
    assert empty.status_code == 400 and empty.json() == {"detail": "Latest run has no reversible file operations"}


def test_a_trial_revert_lists_what_it_would_do_last_change_first(client, test_db, tmp_path):
    for name in ("renamed.jpg", "copied.jpg"):
        (tmp_path / name).write_bytes(b"x")
    path = lambda name: str(tmp_path / name)  # noqa: E731
    run_id = _run_with(test_db, [
        {"operation": "rename", "status": "success", "from_path": path("first.jpg"), "to_path": path("renamed.jpg")},
        {"operation": "Move", "status": "SUCCESS", "from_path": path("was-here.jpg"), "to_path": path("gone.jpg")},
        {"operation": "copy", "status": "success", "from_path": path("source.jpg"), "to_path": path("copied.jpg")},
        {"operation": "copy", "status": "success", "from_path": path("source.jpg"), "to_path": path("no-copy.jpg")},
        {"operation": "delete", "status": "success", "revert_supported": True, "from_path": path("a.jpg"), "to_path": path("b.jpg")},
        {"operation": "Rename", "status": "skipped", "from_path": path("a.jpg"), "to_path": path("b.jpg")},
        {"status": "success", "from_path": path("a.jpg"), "to_path": path("b.jpg")},
        {"operation": "rename", "status": "success", "from_path": "", "to_path": path("b.jpg")},
        "not an operation",
    ])
    assert _differences(_revert(client, dry_run=True).json(), {
        "success": True, "dry_run": True, "run_id": run_id, "reverted": 2, "skipped": 6, "errors": 0, "used_cache_rename_history": False,
        "actions": [
            {"operation": "rename", "status": "skipped", "reason": "missing_paths"},
            {"operation": None, "status": "skipped", "reason": "not_revertable"},
            {"operation": "Rename", "status": "skipped", "reason": "not_revertable"},
            {"operation": "delete", "status": "skipped", "reason": "unsupported_operation"},
            {"operation": "copy", "status": "skipped", "reason": "target_missing"},
            {"operation": "copy", "status": "reverted", "deleted": path("copied.jpg")},
            {"operation": "move", "status": "skipped", "reason": "target_missing"},
            {"operation": "rename", "status": "reverted", "from": path("renamed.jpg"), "to": path("first.jpg")},
        ],
    }) == []
    assert sorted(p.name for p in tmp_path.iterdir()) == ["copied.jpg", "renamed.jpg"]


def test_a_real_revert_moves_the_files_back_and_says_so_when_one_fails(client, test_db, tmp_path):
    (tmp_path / "renamed.jpg").write_bytes(b"x")
    (tmp_path / "stuck.jpg").write_bytes(b"x")
    (tmp_path / "a-file").write_bytes(b"x")
    run_id = _run_with(test_db, [
        {"operation": "rename", "status": "success", "from_path": str(tmp_path / "first.jpg"), "to_path": str(tmp_path / "renamed.jpg")},
        # Its old folder cannot be made: a file has that name
        {"operation": "move", "status": "success", "from_path": str(tmp_path / "a-file" / "old.jpg"), "to_path": str(tmp_path / "stuck.jpg")},
    ])
    answer = _revert(client).json()
    failed = answer["actions"][0]
    assert isinstance(failed.pop("reason"), str)
    assert _differences(answer, {
        "success": False, "dry_run": False, "run_id": run_id, "reverted": 1, "skipped": 0, "errors": 1, "used_cache_rename_history": False,
        "actions": [
            {"operation": "move", "status": "error"},
            {"operation": "rename", "status": "reverted", "from": str(tmp_path / "renamed.jpg"), "to": str(tmp_path / "first.jpg")},
        ],
    }) == []
    assert sorted(p.name for p in tmp_path.iterdir()) == ["a-file", "first.jpg", "stuck.jpg"]


def test_a_run_with_no_saved_changes_is_taken_back_from_the_renames_the_cache_remembers(client, test_db, tmp_path):
    (tmp_path / "Heat (1995) {tmdb-949}.jpg").write_bytes(b"x")
    run_id = _run_with(test_db, [], destination_dir=str(tmp_path))
    _cache(test_db, "movie::tmdb=949", "Heat", 1995, tmdb_id=949, matched=True, payload_json=json.dumps({
        "rename_history": [{"from": "heat.jpg", "to": "Heat (1995) {tmdb-949}.jpg"}, {"from": "", "to": "x.jpg"}, "not a rename"],
    }))
    _cache(test_db, "movie::tmdb=603", "The Matrix", 1999, tmdb_id=603, matched=True, payload_json=json.dumps({"rename_history": []}))

    expected = {
        "success": True, "dry_run": True, "run_id": run_id, "reverted": 1, "skipped": 0, "errors": 0, "used_cache_rename_history": True,
        "actions": [{"operation": "rename", "status": "reverted", "from": str(tmp_path / "Heat (1995) {tmdb-949}.jpg"), "to": str(tmp_path / "heat.jpg")}],
    }
    assert _differences(_revert(client, dry_run=True).json(), expected) == []
    assert _differences(_revert(client).json(), {**expected, "dry_run": False}) == []
    assert [p.name for p in tmp_path.iterdir()] == ["heat.jpg"]
    # The renames are forgotten once they are taken back
    again = _revert(client)
    assert again.status_code == 400 and again.json() == {"detail": "Latest run has no reversible file operations"}


# ---------------------------------------------------------------- pending titles


def _pending(db, key, title, year=None, kind="movie", when=_WHEN):
    db.add(IdarrPendingMatch(asset_key=key, title=title, year=year, asset_type=kind, created_at=when, updated_at=when))
    db.commit()


def _folder_target(db, tmp_path):
    """One sync target whose folder is really there; the folder."""
    folder = tmp_path / "posters"
    (folder / "logos").mkdir(parents=True)
    _store(db, maker_tools_idarr_config={"sync_targets": [{"personal_drive_id": "drive-1", "source_dir": str(folder), "scope_token": "one"}]})
    return folder


def _bare_item(key, title, year, kind, **more):
    """A pending title as it is listed when nothing else is saved about it."""
    search = f"{title} {year}" if year else title
    return {
        "asset_key": key, "title": title, "year": year, "type": kind,
        "created_at": "2026-12-01T10:00:00+00:00", "updated_at": "2026-12-01T10:00:00+00:00",
        "suggested_ids": {"tmdb_id": None, "tvdb_id": None, "imdb_id": None},
        "cache_context": {"matched": False, "last_checked_at": None, "candidate_refreshed_at": None},
        "preview_url": None, "source_filenames": None, "files_type": None, "asset_subtype": None, "pending_status": None,
        "conflict_files": None, "conflict_file_tracked": None, "conflict_target_name": None, "conflict_file_previews": None,
        "pending_entry": {
            "add_tmdb_url_here": "add_tmdb_url_here",
            "google_search": "https://www.google.com/search?q=" + search.replace(" ", "+") + "+site%3Athemoviedb.org",
            "files": "",
        },
        "pending_reason": None, "candidates": [], "resolution_history": [],
        "history": {"unmatched_run_count": 0, "last_unmatched_at": None},
        **more,
    }


def _pending_list(client, **query):
    return client.get("/api/idarr/pending-matches", params={"sync_target_index": 0, **query}).json()


def _candidate(tmdb_id, title, year, kind="movie", **more):
    return {
        "tmdb_id": tmdb_id, "tvdb_id": None, "imdb_id": None, "title": title, "year": year, "poster_url": None, "overview": "",
        "popularity": 0.0, "vote_average": 0.0, "media_type": kind,
        "match_reason": {"score": 100, "reasons": ["exact_title", "year_match"], "summary": "exact_title + year_match"},
        **more,
    }


def test_the_pending_count_counts_every_sync_targets_titles(client, test_db):
    one, two = _two_targets(test_db)
    assert _differences(client.get("/api/idarr/pending-matches/count").json(), {"count": 0}) == []
    _pending(test_db, f"movie::heat::1995::scope={one}", "Heat", 1995)
    _pending(test_db, f"show::dark::2017::scope={two}", "Dark", 2017, "show")
    assert _differences(client.get("/api/idarr/pending-matches/count").json(), {"count": 2}) == []


def test_an_empty_pending_list_answers_the_page_it_was_asked_for(client, test_db):
    _two_targets(test_db)
    assert _differences(_pending_list(client), {"items": [], "total": 0, "limit": None, "offset": 0}) == []
    assert _differences(_pending_list(client, limit=5, offset=2), {"items": [], "total": 0, "limit": 5, "offset": 2}) == []
    assert _differences(_pending_list(client, limit=0, offset=-3), {"items": [], "total": 0, "limit": None, "offset": 0}) == []
    # The list is one sync target's, and it has to be there
    assert client.get("/api/idarr/pending-matches").status_code == 422
    assert client.get("/api/idarr/pending-matches", params={"sync_target_index": 2}).status_code == 400


def test_a_pending_title_with_nothing_else_saved_about_it(client, test_db):
    one, _two = _two_targets(test_db)
    _pending(test_db, f"pending::whoknows::2021::scope={one}", "Who Knows", 2021, "pending")
    assert _differences(_pending_list(client), {
        "items": [_bare_item(f"pending::whoknows::2021::scope={one}", "Who Knows", 2021, "pending")],
        "total": 1, "limit": None, "offset": 0,
    }) == []


def test_a_pending_title_with_everything_saved_about_it(client, test_db, tmp_path):
    folder = _folder_target(test_db, tmp_path)
    logo, kept, gone = folder / "logos" / "Dark (2017).png", folder / "Dark (2017) kept.png", folder / "Dark (2017) gone.png"
    logo.write_bytes(b"x")
    kept.write_bytes(b"x")
    key = "show::dark::2017::scope=one"
    resolved = {
        "resolved_at": _STAMP, "source": "candidate", "tmdb_id": 70523, "tvdb_id": 334824, "imdb_id": "tt5753856",
        "candidate_reason": {"score": 100, "reasons": ["exact_title", "year_match"], "summary": "exact_title + year_match"},
        "action": "resolve", "tmdb_input": None,
    }
    typed = {**resolved, "source": "tmdb_input", "candidate_reason": None, "tmdb_input": "https://www.themoviedb.org/tv/70523"}
    dismissed = {"resolved_at": _STAMP, "source": "manual", "action": "dismiss", "tmdb_id": None, "tvdb_id": None, "imdb_id": None, "candidate_reason": None}
    found = _candidate(70523, "Dark", 2017, "show", tvdb_id=334824, imdb_id="tt5753856", poster_url="https://image.tmdb.org/t/p/w185/dark.jpg", overview="A town.", popularity=81.5, vote_average=8.4)
    _pending(test_db, key, "Dark", 2017, "show")
    _cache(test_db, key, "Dark", 2017, "show", tmdb_id=70523, tvdb_id=334824, imdb_id="tt5753856", last_checked_at=_WHEN, updated_at=_WHEN, payload_json=json.dumps({
        "current_filenames": [str(logo), str(logo)], "files_type": "seasons", "pending_status": "resolved_renamed",
        "pending_entry": {"add_tmdb_url_here": " https://www.themoviedb.org/tv/70523 ", "google_search": " a search ", "files": str(logo), "reason": "ignored here"},
        "pending_reason": " In_Place_Conflict_Kept_Existing ",
        "conflict_files": ["Dark (2017) kept.png", "Dark (2017) gone.png"], "conflict_file_paths": [str(kept), str(gone), " "],
        "conflict_file_tracked": [True, False], "conflict_target_name": "Dark (2017).png",
        "candidate_results": [found], "candidate_refreshed_at": _STAMP, "resolution_history": [resolved, typed, dismissed],
    }))
    for at in (_WHEN, _WHEN - timedelta(days=1)):
        test_db.add(IdarrRun(success=True, completed_at=at, details_json=json.dumps({"unmatched_items": [
            {"title": "Dark", "year": 2017, "type": "show", "source_path": "/elsewhere/Dark (2017).png"},
            {"title": "", "type": "show"}, "not an item",
        ]})))
    test_db.commit()

    stamp = int(_WHEN.timestamp())
    assert _differences(_pending_list(client), {"items": [_bare_item(
        key, "Dark", 2017, "show",
        suggested_ids={"tmdb_id": 70523, "tvdb_id": 334824, "imdb_id": "tt5753856"},
        cache_context={"matched": False, "last_checked_at": "2026-12-01T10:00:00+00:00", "candidate_refreshed_at": _STAMP},
        preview_url=f"/api/idarr/pending-matches/source-image?path={quote(str(logo), safe='')}&t={stamp}",
        source_filenames=["Dark (2017).png"], files_type="show", asset_subtype="logo", pending_status="resolved_renamed",
        conflict_files=["Dark (2017) kept.png", "Dark (2017) gone.png"], conflict_file_tracked=[True, False], conflict_target_name="Dark (2017).png",
        conflict_file_previews=[f"/api/idarr/pending-matches/source-image?path={quote(str(kept), safe='')}", None],
        pending_entry={"add_tmdb_url_here": "https://www.themoviedb.org/tv/70523", "google_search": "a search", "files": str(logo)},
        pending_reason="rename_conflict", candidates=[found], resolution_history=[resolved, typed, dismissed],
        history={"unmatched_run_count": 2, "last_unmatched_at": "2026-12-01T10:00:00+00:00", "source_path": "/elsewhere/Dark (2017).png"},
    )], "total": 1, "limit": None, "offset": 0}) == []


def test_a_pending_title_whose_record_is_gone_is_listed_from_the_last_runs_file(client, test_db, tmp_path):
    _folder_target(test_db, tmp_path)
    key = "movie::heat::1995::scope=one"
    _pending(test_db, key, "Heat", 1995)
    test_db.add(IdarrRun(success=True, completed_at=None, details_json=json.dumps({"unmatched_items": [
        {"title": "Heat", "year": 1995, "type": "Movie", "source_path": "/srv/art/backgrounds/Heat (1995).jpg"},
    ]})))
    test_db.add(IdarrRun(success=True, completed_at=_WHEN, details_json="not json"))
    test_db.add(IdarrRun(success=True, completed_at=_WHEN, details_json=json.dumps(["not details"])))
    test_db.commit()
    assert _differences(_pending_list(client)["items"], [_bare_item(
        key, "Heat", 1995, "movie", source_filenames=["Heat (1995).jpg"], asset_subtype="background",
        history={"unmatched_run_count": 1, "last_unmatched_at": None, "source_path": "/srv/art/backgrounds/Heat (1995).jpg"},
    )]) == []


def test_odd_things_saved_about_a_pending_title_are_listed_by_the_same_rules(client, test_db, tmp_path):
    _folder_target(test_db, tmp_path)
    many = [_candidate(number, f"Heat {number}", 1995) for number in range(1, 13)]
    events = [{"resolved_at": _STAMP, "source": "manual", "action": "dismiss", "tmdb_id": None, "tvdb_id": None, "imdb_id": None, "candidate_reason": None}] * 22
    _pending(test_db, "movie::heat::1995::scope=one", "Heat", 1995, when=_WHEN)
    _cache(test_db, "movie::heat::1995::scope=one", "Heat", 1995, matched=True, payload_json=json.dumps({
        "current_filenames": 7, "files_type": "nonsense", "pending_status": "", "pending_entry": "not an entry",
        "pending_reason": "  Review_Required_Low_Confidence_Alternate ", "conflict_files": "not a list", "conflict_file_paths": None,
        "conflict_file_tracked": {}, "conflict_target_name": 7,
        "candidate_results": ["not a candidate", {"tmdb_id": "949", "title": "no number"}, *many], "resolution_history": ["not an event", *events],
    }))
    _pending(test_db, "movie::ronin::1998::scope=one", "Ronin", 1998, when=_WHEN - timedelta(days=1))
    _cache(test_db, "movie::ronin::1998::scope=one", "Ronin", 1998, payload_json="not json")
    _pending(test_db, "movie::alien::::scope=one", "Alien", None, when=_WHEN - timedelta(days=2))
    _cache(test_db, "movie::alien::::scope=one", "Alien", None, payload_json=json.dumps({"pending_entry": {"reason": "Something Else"}, "candidate_results": {}, "resolution_history": {}}))

    assert _differences(_pending_list(client)["items"], [
        _bare_item(
            "movie::heat::1995::scope=one", "Heat", 1995, "movie",
            cache_context={"matched": True, "last_checked_at": None, "candidate_refreshed_at": None},
            # The first ten saved candidates and the first twenty events are looked at, and what is not one is left out
            pending_reason="low_confidence_alternate", candidates=many[:8], resolution_history=events[:19],
        ),
        _bare_item("movie::ronin::1998::scope=one", "Ronin", 1998, "movie", created_at="2026-11-30T10:00:00+00:00", updated_at="2026-11-30T10:00:00+00:00"),
        _bare_item("movie::alien::::scope=one", "Alien", None, "movie", created_at="2026-11-29T10:00:00+00:00", updated_at="2026-11-29T10:00:00+00:00"),
    ]) == []


def test_a_pending_title_whose_files_are_a_collections_says_so(client, test_db, tmp_path):
    _folder_target(test_db, tmp_path)
    key = "pending::alien::::scope=one"
    _pending(test_db, key, "Alien", None, "pending")
    _cache(test_db, key, "Alien", None, "pending", payload_json=json.dumps({"files_type": "Collections"}))
    assert _differences(_pending_list(client)["items"], [_bare_item(key, "Alien", None, "pending", files_type="collection")]) == []


def test_a_candidate_saved_with_a_review_by_an_early_version_is_listed_without_it(client, test_db, tmp_path):
    _folder_target(test_db, tmp_path)
    reviewed = {**_candidate(949, "Heat", 1995), "review": {"status": "accept", "reviewed_at": _STAMP, "note": None}}
    _pending(test_db, "movie::heat::1995::scope=one", "Heat", 1995)
    _cache(test_db, "movie::heat::1995::scope=one", "Heat", 1995, payload_json=json.dumps({"candidate_results": [reviewed], "candidate_reviews": {"949": reviewed["review"]}}))
    assert _differences(_pending_list(client)["items"], [_bare_item("movie::heat::1995::scope=one", "Heat", 1995, "movie", candidates=[_candidate(949, "Heat", 1995)])]) == []


def test_the_pending_list_is_paged_newest_first_and_kept_to_its_sync_target(client, test_db):
    one, two = _two_targets(test_db)
    for age, title in enumerate(("Newest", "Middle", "Oldest")):
        _pending(test_db, f"movie::{title.lower()}::::scope={one}", title, when=_WHEN - timedelta(days=age))
    _pending(test_db, f"movie::other::::scope={two}", "Other")

    page = _pending_list(client, limit=2, offset=1)
    assert [item["title"] for item in page.pop("items")] == ["Middle", "Oldest"]
    assert _differences(page, {"total": 3, "limit": 2, "offset": 1}) == []
    assert [item["title"] for item in _pending_list(client)["items"]] == ["Newest", "Middle", "Oldest"]
    assert [item["title"] for item in client.get("/api/idarr/pending-matches", params={"sync_target_index": 1}).json()["items"]] == ["Other"]


def test_clearing_the_pending_list_answers_how_many_went_and_keeps_to_its_sync_target(client, test_db):
    one, two = _two_targets(test_db)
    _pending(test_db, f"movie::heat::1995::scope={one}", "Heat", 1995)
    _pending(test_db, f"show::dark::2017::scope={one}", "Dark", 2017, "show")
    _pending(test_db, f"movie::alien::1979::scope={two}", "Alien", 1979)

    cleared = client.post("/api/idarr/pending-matches/clear-all", params={"sync_target_index": 0})
    assert cleared.status_code == 200 and _differences(cleared.json(), {"success": True, "deleted": 2}) == []
    assert _differences(client.post("/api/idarr/pending-matches/clear-all", params={"sync_target_index": 0}).json(), {"success": True, "deleted": 0}) == []
    assert client.get("/api/idarr/pending-matches/count").json() == {"count": 1}
    assert client.post("/api/idarr/pending-matches/clear-all").status_code == 422


# ---------------------------------------------------------------- settling a pending title


def _resolve(client, **body):
    return client.post("/api/idarr/pending-matches/resolve", json={"sync_target_index": 0, **body})


def _candidates(client, **body):
    return client.post("/api/idarr/pending-matches/candidates", json={"sync_target_index": 0, **body})


def _history_of(client, key, title, year, kind):
    """What was done to a title, read back through the candidates route; each event's time checked and taken off."""
    events = _candidates(client, asset_key=key, title=title, year=year, type=kind).json()["resolution_history"]
    for event in events:
        assert datetime.fromisoformat(event.pop("resolved_at")).tzinfo is not None
    return events


def test_settling_a_pending_title_needs_one_that_is_pending_and_an_id(client, test_db):
    _pending(test_db, "movie::heat::1995", "Heat", 1995)
    assert (_resolve(client, asset_key=" ").status_code, _resolve(client, asset_key=" ").json()) == (400, {"detail": "asset_key is required"})
    assert (_resolve(client, asset_key="movie::gone::2000").status_code, _resolve(client, asset_key="movie::gone::2000").json()) == (404, {"detail": "Pending match not found"})
    without_an_id = _resolve(client, asset_key="movie::heat::1995", action="resolve")
    assert (without_an_id.status_code, without_an_id.json()) == (400, {"detail": "Provide at least one ID to resolve"})
    assert _resolve(client, asset_key="movie::heat::1995", action="forget").status_code == 422
    assert client.post("/api/idarr/pending-matches/resolve", json={"asset_key": "movie::heat::1995"}).status_code == 422


def test_each_way_of_settling_a_pending_title_answers_what_was_done(client, test_db, monkeypatch):
    for title, year in (("Heat", 1995), ("Alien", 1979), ("Ronin", 1998), ("Dune", 2021), ("Tenet", 2020)):
        _pending(test_db, f"movie::{title.lower()}::{year}", title, year)
    _cache(test_db, "movie::heat::1995", "Heat", 1995, payload_json=json.dumps({"candidate_results": [_candidate(949, "Heat", 1995, imdb_id="tt0113277")]}))
    _cache(test_db, "movie::ronin::1998", "Ronin", 1998, tmdb_id=8195, tvdb_id=11, imdb_id=" tt0122690 ")

    picked = _resolve(client, asset_key="movie::heat::1995", action="resolve", tmdb_id=949, mark_as_renamed=True)
    assert picked.status_code == 200 and _differences(picked.json(), {"success": True, "action": "resolve", "asset_key": "movie::heat::1995"}) == []
    assert _differences(_resolve(client, asset_key="movie::alien::1979", action="resolve", imdb_id=" tt0078748 ").json(), {"success": True, "action": "resolve", "asset_key": "movie::alien::1979"}) == []
    # A key sent with spaces around it is answered without them
    assert _differences(_resolve(client, asset_key=" movie::ronin::1998 ", action="dismiss").json(), {"success": True, "action": "dismiss", "asset_key": "movie::ronin::1998"}) == []
    assert _differences(_resolve(client, asset_key="movie::dune::2021", action="ignore").json(), {"success": True, "action": "ignore", "asset_key": "movie::dune::2021"}) == []
    # Typing "ignore" where the TMDB address goes ignores the title
    assert _differences(_resolve(client, asset_key="movie::tenet::2020", tmdb_input=" Ignore ").json(), {"success": True, "action": "ignore", "asset_key": "movie::tenet::2020"}) == []
    assert client.get("/api/idarr/pending-matches/count").json() == {"count": 0}

    test_db.add(Setting(key="tmdb_api_key", value="tmdb-key"))
    test_db.commit()
    _fake_tmdb(monkeypatch, {"/search/movie": {"results": []}})
    reason = {"score": 100, "reasons": ["exact_title", "year_match"], "summary": "exact_title + year_match"}
    assert _differences(_history_of(client, "movie::heat::1995", "Heat", 1995, "movie"), [
        {"source": "candidate", "tmdb_id": 949, "tvdb_id": None, "imdb_id": "tt0113277", "candidate_reason": reason, "action": "resolve", "tmdb_input": None},
    ]) == []
    assert _differences(_history_of(client, "movie::alien::1979", "Alien", 1979, "movie"), [
        {"source": "manual", "tmdb_id": None, "tvdb_id": None, "imdb_id": "tt0078748", "candidate_reason": None, "action": "resolve", "tmdb_input": None},
    ]) == []
    assert _differences(_history_of(client, "movie::ronin::1998", "Ronin", 1998, "movie"), [
        {"source": "manual", "action": "dismiss", "tmdb_id": 8195, "tvdb_id": 11, "imdb_id": "tt0122690", "candidate_reason": None},
    ]) == []
    assert _differences(_history_of(client, "movie::dune::2021", "Dune", 2021, "movie"), [
        {"source": "manual", "action": "ignore", "tmdb_id": None, "tvdb_id": None, "imdb_id": None, "candidate_reason": None},
    ]) == []


def test_a_typed_tmdb_address_settles_a_pending_title_and_is_kept_in_its_history(client, test_db, monkeypatch):
    test_db.add(Setting(key="tmdb_api_key", value="tmdb-key"))
    _pending(test_db, "pending::dark::2017", "Dark", 2017, "pending")
    _fake_tmdb(monkeypatch, {"/tv/70523": {"name": "Dark", "first_air_date": "2017-12-01"}, "/search/tv": {"results": []}})

    settled = _resolve(client, asset_key="pending::dark::2017", tmdb_input="https://www.themoviedb.org/tv/70523-dark")
    assert settled.status_code == 200 and _differences(settled.json(), {"success": True, "action": "resolve", "asset_key": "pending::dark::2017"}) == []
    assert _differences(_history_of(client, "show::dark::2017", "Dark", 2017, "show"), [
        {"source": "tmdb_input", "tmdb_id": 70523, "tvdb_id": None, "imdb_id": None, "candidate_reason": None, "action": "resolve", "tmdb_input": "https://www.themoviedb.org/tv/70523-dark"},
    ]) == []


@pytest.fixture
def quick_add(test_db, tmp_path, monkeypatch):
    """A pending quick-add file in a sync target's folder, with the job queue stood in for; the title's key and the jobs handed over."""
    from core.job_queue import job_queue

    folder = _folder_target(test_db, tmp_path)
    (folder / "who knows.jpg").write_bytes(b"x")
    _pending(test_db, "pending::whoknows::2021::scope=one", "Who Knows", 2021, "pending")
    submitted = []
    monkeypatch.setattr(job_queue, "submit", lambda *args, **kwargs: submitted.append(args))
    return "pending::whoknows::2021::scope=one", submitted


def _ignore_and_upload(client, **body):
    return client.post("/api/idarr/pending-matches/ignore-and-upload", json={"sync_target_index": 0, **body})


def test_ignoring_a_quick_add_file_answers_the_job_that_uploads_it(client, test_db, quick_add):
    key, submitted = quick_add
    ignored = _ignore_and_upload(client, asset_key=key, relative_path="who knows.jpg")
    job = test_db.query(Job).one()
    assert ignored.status_code == 200 and _differences(ignored.json(), {"success": True, "asset_key": key, "upload_job_id": job.id}) == []
    assert len(submitted) == 1 and _listed(client)["items"][0]["asset_key"] == key


def test_ignoring_a_quick_add_file_without_uploading_it_answers_no_job(client, test_db, quick_add):
    key, submitted = quick_add
    assert _differences(_ignore_and_upload(client, asset_key=key, upload=False).json(), {"success": True, "asset_key": key, "upload_job_id": None}) == []
    assert submitted == [] and test_db.query(Job).count() == 0


def test_ignoring_a_quick_add_file_refuses_what_it_cannot_do(client, quick_add):
    key, submitted = quick_add
    refused = [
        (_ignore_and_upload(client, asset_key=" ", relative_path="who knows.jpg"), 400, "asset_key is required"),
        (_ignore_and_upload(client, asset_key=key), 400, "relative_path is required to upload"),
        (_ignore_and_upload(client, asset_key="pending::gone::::scope=one", relative_path="who knows.jpg"), 404, "Pending match not found; it may already be resolved on the IDarr page"),
        (_ignore_and_upload(client, asset_key=key, relative_path="not there.jpg"), 404, "Source image not found."),
    ]
    assert [(answer.status_code, answer.json()) for answer, _status, _detail in refused] == [(status, {"detail": detail}) for _answer, status, detail in refused]
    assert submitted == []


# ---------------------------------------------------------------- candidates for a pending title


def test_candidates_are_what_tmdb_found_each_with_why_it_fits(client, test_db, monkeypatch):
    test_db.add(Setting(key="tmdb_api_key", value="tmdb-key"))
    _two_targets(test_db)
    key = "pending::heat::1995::scope=one"
    _pending(test_db, key, "Heat", 1995, "pending")
    _fake_tmdb(monkeypatch, {
        "/search/movie": {"results": [
            {"id": 949, "title": "Heat", "release_date": "1995-12-15", "poster_path": "/heat.jpg", "overview": " A crew. ", "popularity": 55, "vote_average": 8.3},
            {"id": 949, "title": "Heat again"}, {"title": "no id"}, "not a hit",
            {"id": 9, "title": "The Heat of the Day", "release_date": "soon"},
        ]},
        "/search/tv": {"results": [{"id": 949, "name": "Cold", "first_air_date": "1995-01-01"}, {"id": 12, "name": "Elsewhere", "first_air_date": "2001-05-05"}]},
        "/movie/949/external_ids": {"imdb_id": "tt0113277", "tvdb_id": None},
        "/tv/949/external_ids": {"imdb_id": "", "tvdb_id": 77},
    })

    found = [
        _candidate(949, "Heat", 1995, imdb_id="tt0113277", poster_url="https://image.tmdb.org/t/p/w185/heat.jpg", overview="A crew.", popularity=55.0, vote_average=8.3),
        _candidate(9, "The Heat of the Day", None, match_reason={"score": 40, "reasons": ["title_close"], "summary": "title_close"}),
        _candidate(949, "Cold", 1995, "show", tvdb_id=77, match_reason={"score": 30, "reasons": ["year_match"], "summary": "year_match"}),
        _candidate(12, "Elsewhere", 2001, "show", match_reason={"score": 0, "reasons": ["tmdb_rank"], "summary": "tmdb_rank"}),
    ]
    answer = _candidates(client, asset_key=f" {key} ", title=" Heat ", year=1995, type=" Pending ")
    assert answer.status_code == 200
    assert _differences(answer.json(), {"asset_key": key, "title": "Heat", "year": 1995, "type": "pending", "candidates": found, "resolution_history": []}) == []

    # The pending list carries them from then on
    (listed,) = _pending_list(client)["items"]
    assert datetime.fromisoformat(listed["cache_context"].pop("candidate_refreshed_at")).tzinfo is not None
    assert _differences(listed, _bare_item(key, "Heat", 1995, "pending", candidates=found, cache_context={"matched": False, "last_checked_at": None})) == []


def test_candidates_for_a_title_with_no_key_of_its_own_go_by_its_name_year_and_type(client, test_db, monkeypatch):
    test_db.add(Setting(key="tmdb_api_key", value="tmdb-key"))
    _two_targets(test_db)
    _fake_tmdb(monkeypatch, {"/search/collection": {"results": [{"id": 264, "name": "Alien Collection", "poster_path": ""}]}})
    assert _differences(_candidates(client, title="Alien Collection", type="collections").json(), {
        "asset_key": "collection::aliencollection::::scope=one", "title": "Alien Collection", "year": None, "type": "collection",
        "candidates": [_candidate(264, "Alien Collection", None, "collection", match_reason={"score": 70, "reasons": ["exact_title"], "summary": "exact_title"})],
        "resolution_history": [],
    }) == []
    _fake_tmdb(monkeypatch, {"/search/tv": {"results": []}})
    seasons = _candidates(client, title="Dark", year=2017, type="season").json()
    assert _differences(seasons, {"asset_key": "show::dark::2017::scope=one", "title": "Dark", "year": 2017, "type": "show", "candidates": [], "resolution_history": []}) == []


def test_candidates_refuse_what_they_cannot_look_up(client, test_db, monkeypatch):
    def refused(**body):
        answer = _candidates(client, **body)
        return answer.status_code, answer.json()["detail"]

    assert refused(title=" ", type="movie") == (400, "title is required")
    assert refused(title="Heat", type="episode") == (400, "type must be one of: movie, show, season, collection, pending")
    assert refused(title="Heat", type="movie") == (400, "TMDB API key is not configured. Add it in Settings → General → API Keys.")
    test_db.add(Setting(key="tmdb_api_key", value="tmdb-key"))
    test_db.commit()
    _fake_tmdb(monkeypatch, {})
    status, detail = refused(title="Heat", type="movie")
    assert status == 502 and detail.startswith("TMDB candidate lookup failed: ")
    assert client.post("/api/idarr/pending-matches/candidates", json={"title": "Heat", "type": "movie"}).status_code == 422


# ---------------------------------------------------------------- setting a source file aside


def _archive(client, **body):
    return client.post("/api/idarr/source-file/archive", json={"sync_target_index": 0, **body})


def test_setting_a_source_file_aside_answers_where_it_went(client, test_db, tmp_path, monkeypatch):
    import api.idarr as idarr_api

    folder = _folder_target(test_db, tmp_path)
    aside = tmp_path / "config" / "idarr" / "duplicates"
    monkeypatch.setattr(idarr_api.app_settings, "config_dir", tmp_path / "config")
    monkeypatch.setattr(idarr_api.time, "time", lambda: 1700000000.9)
    (folder / "Heat (1995).jpg").write_bytes(b"first")
    (folder / "logos" / "heat (1995).JPG").write_bytes(b"second")

    first = _archive(client, filename=" /somewhere/else/HEAT (1995).jpg ")
    assert first.status_code == 200
    assert _differences(first.json(), {"success": True, "filename": "HEAT (1995).jpg", "archived_path": str(aside / "HEAT (1995).jpg")}) == []
    # A second file of the same name is kept beside the first
    second = _archive(client, filename="HEAT (1995).jpg")
    assert _differences(second.json(), {"success": True, "filename": "HEAT (1995).jpg", "archived_path": str(aside / "heat (1995)_1700000000.JPG")}) == []
    assert sorted(path.name for path in aside.iterdir()) == ["HEAT (1995).jpg", "heat (1995)_1700000000.JPG"]
    assert not list(folder.rglob("*.jp*g")) and not list(folder.rglob("*.JPG"))
    # A file that is no longer there is passed over
    assert _differences(_archive(client, filename="HEAT (1995).jpg").json(), {"success": True, "filename": "HEAT (1995).jpg", "skipped": True, "archived_path": None}) == []


def test_setting_a_source_file_aside_refuses_what_it_cannot_do(client, test_db, tmp_path):
    no_folders = _archive(client, filename="Heat (1995).jpg")
    assert (no_folders.status_code, no_folders.json()) == (400, {"detail": "sync_target_index must be between 0 and 0"})
    _folder_target(test_db, tmp_path)
    no_name = _archive(client, filename=" ")
    assert (no_name.status_code, no_name.json()) == (400, {"detail": "filename is required"})
    assert _archive(client).status_code == 422


def test_an_upload_answers_with_the_folder_and_the_names_stored_and_skipped(client, test_db, tmp_path):
    source = tmp_path / "source"
    _store(test_db, maker_tools_idarr_config={"sync_targets": [{"personal_drive_id": "drive-1", "source_dir": str(source)}]})
    files = [("files", ("a.jpg", b"one", "image/jpeg")), ("files", ("notes.txt", b"x", "text/plain")), ("files", ("b.png", b"two", "image/png"))]

    answer = client.post("/api/idarr/upload", data={"sync_target_index": "0"}, files=files).json()

    assert _differences(answer, {
        "success": True, "source_dir": str(source), "uploaded_count": 2, "skipped_count": 1, "uploaded": ["a.jpg", "b.png"], "skipped": ["notes.txt"],
    }) == []
