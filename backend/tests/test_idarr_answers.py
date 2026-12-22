"""What the IDarr settings, run, ignore list and cache routes answer with, whole."""
import hashlib
import json
from datetime import datetime, timedelta, timezone

from models.idarr import IdarrAssetCache, IdarrPendingMatch, IdarrRun, build_idarr_scope_token
from models.job import Job
from models.setting import Setting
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
    assert missing.status_code == 400 and missing.json() == {"detail": "sync_target_index is required"}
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
    assert missing.status_code == 400 and missing.json() == {"detail": "sync_target_index is required"}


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

    assert _differences(client.post("/api/idarr/cache/maintenance", json={"action": "prune_orphaned_scopes"}).json(), {
        "success": True, "action": "prune_orphaned_scopes", "deleted": 8, "runs_deleted": 3, "cache_deleted": 3, "pending_deleted": 1,
        "settings_deleted": 1, "legacy_runs_deleted": 1, "orphaned_scopes": ["gone", "older"], "purged_items": [],
    }) == []
    assert _differences(client.post("/api/idarr/cache/maintenance", json={"action": "prune_orphaned_scopes"}).json(), {
        "success": True, "action": "prune_orphaned_scopes", "deleted": 0, "runs_deleted": 0, "cache_deleted": 0, "pending_deleted": 0,
        "settings_deleted": 0, "legacy_runs_deleted": 0, "orphaned_scopes": [], "purged_items": [],
    }) == []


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
