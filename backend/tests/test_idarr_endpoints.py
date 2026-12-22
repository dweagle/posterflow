"""IDarr API endpoints: config round-trips, run history retention, uploads,
pending-match resolve/dismiss, cache stats/maintenance, last-run and export."""

import json
from datetime import datetime, timezone
from types import SimpleNamespace
from urllib.parse import urlencode

import requests

from models.idarr import IdarrAssetCache, IdarrPendingMatch, IdarrRun, prune_idarr_run_history, compact_idarr_run_details_history
from models.setting import Setting


def test_idarr_config_get_returns_defaults_when_missing(client):
    response = client.get("/api/idarr/")
    assert response.status_code == 200
    data = response.json()
    assert "incoming_dir" not in data
    assert data["auto_rename_quick_add"] is True
    assert data["frequency_days"] == 30
    assert data["tvdb_frequency"] == 7


def test_idarr_config_save_and_get_round_trip(client, test_db):
    payload = {
        "sync_targets": [
            {
                "label": "Drive 1",
                "personal_drive_id": "folder-123",
                "source_dir": "/tmp/output",
            }
        ],
        "tmdb_api_key": "tmdb-key",
        "auto_rename_quick_add": False,
        "remove_non_image_files": True,
        "show_unmatched": True,
        "pending_matches": True,
        "skip_collections": False,
        "limit": 50,
        "frequency_days": 15,
        "tvdb_frequency": 5,
    }

    save_response = client.post("/api/idarr/", json=payload)
    assert save_response.status_code == 200
    assert save_response.json()["success"] is True

    persisted = test_db.query(Setting).filter(Setting.key == "maker_tools_idarr_config").first()
    assert persisted is not None

    get_response = client.get("/api/idarr/")
    assert get_response.status_code == 200
    data = get_response.json()
    assert "incoming_dir" not in data
    assert len(data["sync_targets"]) == 1
    assert data["sync_targets"][0]["personal_drive_id"] == "folder-123"
    assert data["sync_targets"][0]["source_dir"] == "/tmp/output"
    assert isinstance(data["sync_targets"][0].get("scope_token"), str)
    assert data["sync_targets"][0]["scope_token"].strip()
    # tmdb_api_key is promoted to the global setting on save and stripped from the config JSON
    assert data["tmdb_api_key"] == ""
    global_key = test_db.query(Setting).filter(Setting.key == "tmdb_api_key").first()
    assert global_key is not None
    assert global_key.value == "tmdb-key"
    assert data["auto_rename_quick_add"] is False
    assert data["frequency_days"] == 15
    assert data["tvdb_frequency"] == 5


def test_idarr_config_path_change_preserves_scope_token(client, test_db):
    initial_payload = {
        "sync_targets": [
            {
                "label": "Drive 1",
                "personal_drive_id": "folder-123",
                "source_dir": "/tmp/output-a",
            }
        ],
        "tmdb_api_key": "tmdb-key",
    }

    first_save = client.post("/api/idarr/", json=initial_payload)
    assert first_save.status_code == 200

    first_get = client.get("/api/idarr/")
    assert first_get.status_code == 200
    first_scope_token = str(first_get.json()["sync_targets"][0].get("scope_token") or "")
    assert first_scope_token

    updated_payload = {
        "sync_targets": [
            {
                "label": "Drive 1",
                "personal_drive_id": "folder-123",
                "source_dir": "/tmp/output-b",
            }
        ],
        "tmdb_api_key": "tmdb-key",
    }

    second_save = client.post("/api/idarr/", json=updated_payload)
    assert second_save.status_code == 200

    second_get = client.get("/api/idarr/")
    assert second_get.status_code == 200
    second_target = second_get.json()["sync_targets"][0]
    assert second_target["source_dir"] == "/tmp/output-b"
    assert str(second_target.get("scope_token") or "") == first_scope_token


def test_prune_idarr_run_history_keeps_latest_per_scope(test_db):
    scope_token = "scope-test-1"
    for index in range(6):
        test_db.add(
            IdarrRun(
                job_id=1000 + index,
                success=True,
                source_dir="/tmp/idarr-scope-a",
                scope_token=scope_token,
                unmatched_count=0,
            )
        )
    test_db.commit()

    deleted = prune_idarr_run_history(test_db, keep_latest=3, scope_token=scope_token)
    test_db.commit()

    assert deleted == 3
    remaining = (
        test_db.query(IdarrRun)
        .filter(IdarrRun.scope_token == scope_token)
        .order_by(IdarrRun.id.desc())
        .all()
    )
    assert len(remaining) == 3
    assert [row.job_id for row in remaining] == [1005, 1004, 1003]


def test_prune_idarr_run_history_handles_legacy_blank_scope_bucket(test_db):
    for index in range(5):
        test_db.add(
            IdarrRun(
                job_id=2000 + index,
                success=True,
                source_dir="/tmp/idarr-legacy",
                scope_token=None,
                unmatched_count=0,
            )
        )
    test_db.commit()

    deleted = prune_idarr_run_history(test_db, keep_latest=2, scope_token=None)
    test_db.commit()

    assert deleted == 3
    remaining = (
        test_db.query(IdarrRun)
        .filter(IdarrRun.scope_token.is_(None))
        .order_by(IdarrRun.id.desc())
        .all()
    )
    assert len(remaining) == 2
    assert [row.job_id for row in remaining] == [2004, 2003]


def test_compact_idarr_run_details_history_keeps_latest_full_payload(test_db):
    scope_token = "scope-compact-1"

    def _details(operation_count: int) -> str:
        rows = [
            {
                "operation": "rename",
                "status": "success",
                "reason": "in_place_rename",
                "from_path": f"/tmp/from_{index}.jpg",
                "to_path": f"/tmp/to_{index}.jpg",
            }
            for index in range(operation_count)
        ]
        return json.dumps({"file_operations": rows, "unmatched_items": []})

    for index in range(3):
        test_db.add(
            IdarrRun(
                job_id=3000 + index,
                success=True,
                source_dir="/tmp/idarr-scope-b",
                scope_token=scope_token,
                details_json=_details(10 + index),
                unmatched_count=0,
            )
        )
    test_db.commit()

    compacted = compact_idarr_run_details_history(test_db, keep_full_latest=1, scope_token=scope_token)
    test_db.commit()

    assert compacted == 2

    rows = (
        test_db.query(IdarrRun)
        .filter(IdarrRun.scope_token == scope_token)
        .order_by(IdarrRun.id.desc())
        .all()
    )
    assert len(rows) == 3

    latest_payload = json.loads(rows[0].details_json or "{}")
    assert isinstance(latest_payload.get("file_operations"), list)
    assert "file_operation_summary" not in latest_payload

    older_payload = json.loads(rows[1].details_json or "{}")
    assert "file_operations" not in older_payload
    assert older_payload.get("file_operations_compacted") is True
    summary = older_payload.get("file_operation_summary")
    assert isinstance(summary, dict)
    assert int(summary.get("total_operations") or 0) > 0
    assert isinstance(older_payload.get("file_operations_sample"), list)


def test_idarr_upload_files_to_selected_sync_target(client, test_db, tmp_path):
    source_dir = tmp_path / "idarr-source"
    payload = {
        "sync_targets": [
            {
                "label": "Drive 1",
                "personal_drive_id": "folder-123",
                "source_dir": str(source_dir),
            }
        ],
        "tmdb_api_key": "tmdb-key",
    }

    upsert_value = Setting(key="maker_tools_idarr_config", value=json.dumps(payload))
    test_db.add(upsert_value)
    test_db.commit()

    response = client.post(
        "/api/idarr/upload",
        data={"sync_target_index": "0"},
        files=[("files", ("test.jpg", b"sample-bytes", "image/jpeg"))],
    )

    assert response.status_code == 200
    data = response.json()
    assert data["success"] is True
    assert data["uploaded_count"] == 1
    assert (source_dir / data["uploaded"][0]).exists()


def test_idarr_upload_stores_each_file_before_reading_the_next(client, test_db, tmp_path, monkeypatch):
    """A large drop is never held in memory whole: each file is written as soon as it is read."""
    import api.idarr as idarr_api
    from starlette.datastructures import UploadFile

    source_dir = tmp_path / "idarr-source"
    payload = {"sync_targets": [{"label": "Drive 1", "personal_drive_id": "folder-123", "source_dir": str(source_dir)}], "tmdb_api_key": "tmdb-key"}
    test_db.add(Setting(key="maker_tools_idarr_config", value=json.dumps(payload)))
    test_db.commit()

    events = []
    real_read, real_store = UploadFile.read, idarr_api.store_idarr_upload

    async def read(self, size=-1):
        events.append(f"read {self.filename}")
        return await real_read(self, size)

    def store(source_dir, is_asset_drive, filename, data):
        events.append(f"store {filename}")
        return real_store(source_dir, is_asset_drive, filename, data)

    monkeypatch.setattr(UploadFile, "read", read)
    monkeypatch.setattr(idarr_api, "store_idarr_upload", store)

    response = client.post(
        "/api/idarr/upload",
        data={"sync_target_index": "0"},
        files=[("files", ("a.jpg", b"first", "image/jpeg")), ("files", ("notes.txt", b"x", "text/plain")), ("files", ("b.jpg", b"second", "image/jpeg"))],
    )

    assert response.status_code == 200
    assert events == ["read a.jpg", "store a.jpg", "store notes.txt", "read b.jpg", "store b.jpg"]
    data = response.json()
    assert data["uploaded"] == ["a.jpg", "b.jpg"] and data["skipped"] == ["notes.txt"]
    assert (source_dir / "a.jpg").read_bytes() == b"first" and (source_dir / "b.jpg").read_bytes() == b"second"


def test_idarr_upload_rejects_when_no_valid_images(client, test_db, tmp_path):
    source_dir = tmp_path / "idarr-source"
    payload = {
        "sync_targets": [
            {
                "label": "Drive 1",
                "personal_drive_id": "folder-123",
                "source_dir": str(source_dir),
            }
        ],
        "tmdb_api_key": "tmdb-key",
    }

    test_db.add(Setting(key="maker_tools_idarr_config", value=json.dumps(payload)))
    test_db.commit()

    response = client.post(
        "/api/idarr/upload",
        data={"sync_target_index": "0"},
        files=[("files", ("notes.txt", b"not-image", "text/plain"))],
    )

    assert response.status_code == 400
    assert "No valid image files" in response.json()["detail"]


def test_idarr_pending_matches_returns_empty_list(client):
    client.post(
        "/api/idarr/",
        json={
            "sync_targets": [{"label": "Drive 1", "personal_drive_id": "folder-123", "source_dir": ""}],
            "tmdb_api_key": "",
        },
    )
    response = client.get("/api/idarr/pending-matches", params={"sync_target_index": 0})
    assert response.status_code == 200
    data = response.json()
    assert data["items"] == []


def test_idarr_pending_matches_includes_pending_reason_from_cache_payload(client, test_db):
    client.post(
        "/api/idarr/",
        json={
            "sync_targets": [{"label": "Drive 1", "personal_drive_id": "folder-123", "source_dir": ""}],
            "tmdb_api_key": "",
        },
    )

    pending_key = "movie::zacksnydersjusticeleague::2021"
    test_db.add(
        IdarrPendingMatch(
            asset_key=pending_key,
            title="Zack Snyder's Justice League",
            year=2021,
            asset_type="movie",
        )
    )
    test_db.add(
        IdarrAssetCache(
            asset_key=pending_key,
            title="Zack Snyder's Justice League",
            year=2021,
            asset_type="movie",
            tmdb_id=791373,
            imdb_id="tt12361974",
            matched=True,
            payload_json=json.dumps({"pending_reason": "rename_conflict"}),
        )
    )
    test_db.commit()

    response = client.get("/api/idarr/pending-matches", params={"sync_target_index": 0})
    assert response.status_code == 200
    items = response.json()["items"]
    assert len(items) == 1
    assert items[0]["asset_key"] == pending_key
    assert items[0].get("pending_reason") == "rename_conflict"


def test_idarr_pending_matches_builds_preview_url_from_source_dir_fallback(client, test_db, tmp_path):
    source_dir = tmp_path / "idarr-source"
    source_dir.mkdir(parents=True, exist_ok=True)
    source_file = source_dir / "The Outlaws (2017).jpg"
    source_file.write_bytes(b"image")

    client.post(
        "/api/idarr/",
        json={
            "sync_targets": [{"label": "Drive 1", "personal_drive_id": "folder-123", "source_dir": str(source_dir)}],
            "tmdb_api_key": "",
        },
    )

    config_response = client.get("/api/idarr/")
    assert config_response.status_code == 200
    scope_token = str(config_response.json()["sync_targets"][0].get("scope_token") or "").strip()
    assert scope_token

    pending_key = f"movie::theoutlaws::2017::scope={scope_token}"
    test_db.add(
        IdarrPendingMatch(
            asset_key=pending_key,
            title="The Outlaws",
            year=2017,
            asset_type="movie",
        )
    )
    test_db.add(
        IdarrAssetCache(
            asset_key=pending_key,
            title="The Outlaws",
            year=2017,
            asset_type="movie",
            payload_json=json.dumps({}),
        )
    )
    test_db.commit()

    response = client.get("/api/idarr/pending-matches", params={"sync_target_index": 0})
    assert response.status_code == 200
    items = response.json()["items"]
    assert len(items) == 1
    assert isinstance(items[0].get("preview_url"), str)
    assert "/api/idarr/pending-matches/source-image?path=" in str(items[0].get("preview_url"))


def test_idarr_pending_matches_clear_all_endpoint(client, test_db):
    test_db.add_all([
        IdarrPendingMatch(asset_key="movie::a::2020", title="A", year=2020, asset_type="movie"),
        IdarrPendingMatch(asset_key="movie::b::2021", title="B", year=2021, asset_type="movie"),
    ])
    test_db.commit()

    response = client.post("/api/idarr/pending-matches/clear-all", params={"sync_target_index": 0})
    assert response.status_code == 200
    payload = response.json()
    assert payload["success"] is True
    assert payload["deleted"] == 2

    remaining = test_db.query(IdarrPendingMatch).count()
    assert remaining == 0


def test_idarr_resolve_pending_match_not_found_returns_404(client):
    response = client.post(
        "/api/idarr/pending-matches/resolve",
        json={
            "asset_key": "movie::missing::2024",
            "action": "resolve",
            "tmdb_id": 123,
            "sync_target_index": 0,
        },
    )
    assert response.status_code == 404
    assert response.json()["detail"] == "Pending match not found"


def test_idarr_resolve_pending_match_requires_at_least_one_id(client, test_db):
    row = IdarrPendingMatch(
        asset_key="movie::sample::2020",
        title="Sample",
        year=2020,
        asset_type="movie",
    )
    test_db.add(row)
    test_db.commit()

    response = client.post(
        "/api/idarr/pending-matches/resolve",
        json={
            "asset_key": "movie::sample::2020",
            "action": "resolve",
            "sync_target_index": 0,
        },
    )
    assert response.status_code == 400
    assert response.json()["detail"] == "Provide at least one ID to resolve"


def test_idarr_resolve_pending_match_success_updates_cache_and_removes_pending(client, test_db):
    pending = IdarrPendingMatch(
        asset_key="movie::inception::2010",
        title="Inception",
        year=2010,
        asset_type="movie",
    )
    test_db.add(pending)
    test_db.commit()

    response = client.post(
        "/api/idarr/pending-matches/resolve",
        json={
            "asset_key": "movie::inception::2010",
            "action": "resolve",
            "tmdb_id": 27205,
            "sync_target_index": 0,
        },
    )
    assert response.status_code == 200
    data = response.json()
    assert data["success"] is True
    assert data["action"] == "resolve"

    pending_row = test_db.query(IdarrPendingMatch).filter(IdarrPendingMatch.asset_key == "movie::inception::2010").first()
    assert pending_row is None

    cache_row = test_db.query(IdarrAssetCache).filter(IdarrAssetCache.asset_key == "movie::inception::2010").first()
    assert cache_row is not None
    assert cache_row.tmdb_id == 27205
    assert cache_row.matched is True


def test_idarr_dismiss_conflict_deletes_leftover_cache_row(client, test_db):
    """Dismissing a conflict-keyed entry deletes its leftover cache row on the spot."""
    conflict_key = "movie::sometitle::2020::conflict=abcd1234"
    test_db.add(IdarrPendingMatch(asset_key=conflict_key, title="Some Title", year=2020, asset_type="movie"))
    test_db.add(IdarrAssetCache(
        asset_key=conflict_key, title="Some Title", year=2020, asset_type="movie", matched=False,
        payload_json=json.dumps({"pending_reason": "rename_conflict", "conflict_files": ["a.png", "b.png"]}),
    ))
    test_db.commit()

    response = client.post(
        "/api/idarr/pending-matches/resolve",
        json={"asset_key": conflict_key, "action": "dismiss", "sync_target_index": 0},
    )
    assert response.status_code == 200

    assert test_db.query(IdarrPendingMatch).filter(IdarrPendingMatch.asset_key == conflict_key).first() is None
    assert test_db.query(IdarrAssetCache).filter(IdarrAssetCache.asset_key == conflict_key).first() is None


def test_idarr_dismiss_non_conflict_keeps_row_marked_dismissed(client, test_db):
    """A normal dismiss keeps the cache row marked dismissed (suppressed, not deleted)."""
    key = "movie::sometitle::2020"
    test_db.add(IdarrPendingMatch(asset_key=key, title="Some Title", year=2020, asset_type="movie"))
    test_db.add(IdarrAssetCache(
        asset_key=key, title="Some Title", year=2020, asset_type="movie", matched=False,
        payload_json=json.dumps({"status": "not_found"}),
    ))
    test_db.commit()

    response = client.post(
        "/api/idarr/pending-matches/resolve",
        json={"asset_key": key, "action": "dismiss", "sync_target_index": 0},
    )
    assert response.status_code == 200

    assert test_db.query(IdarrPendingMatch).filter(IdarrPendingMatch.asset_key == key).first() is None
    cache_row = test_db.query(IdarrAssetCache).filter(IdarrAssetCache.asset_key == key).first()
    assert cache_row is not None
    assert json.loads(cache_row.payload_json).get("status") == "dismissed"


def test_idarr_resolve_removes_other_type_provisional_unmatched_row(client, test_db):
    """Resolving a pending match to a different type than the runner inferred must clear the
    inferred-type provisional unmatched cache row, so it doesn't linger as unmatched/stale."""
    # The runner originally guessed "movie" and left a provisional unmatched cache row.
    test_db.add(IdarrAssetCache(
        asset_key="movie::someshow::2021",
        title="Some Show",
        year=2021,
        asset_type="movie",
        matched=False,
        payload_json=json.dumps({"status": "not_found"}),
    ))
    # A distinct, already-resolved item that merely shares the title/year must NOT be touched.
    test_db.add(IdarrAssetCache(
        asset_key="movie::someshow::2021::tmdb=999",
        title="Some Show",
        year=2021,
        asset_type="movie",
        tmdb_id=999,
        matched=True,
        payload_json="{}",
    ))
    test_db.add(IdarrPendingMatch(
        asset_key="pending::someshow::2021",
        title="Some Show",
        year=2021,
        asset_type="pending",
    ))
    test_db.commit()

    response = client.post(
        "/api/idarr/pending-matches/resolve",
        json={
            "asset_key": "pending::someshow::2021",
            "action": "resolve",
            "tmdb_id": 555,
            "tmdb_type": "show",
            "sync_target_index": 0,
        },
    )
    assert response.status_code == 200

    # The inferred-type provisional unmatched row is gone.
    assert test_db.query(IdarrAssetCache).filter(IdarrAssetCache.asset_key == "movie::someshow::2021").first() is None
    # The pending placeholder is gone, the resolved row exists under the show key.
    assert test_db.query(IdarrPendingMatch).filter(IdarrPendingMatch.asset_key == "pending::someshow::2021").first() is None
    assert test_db.query(IdarrAssetCache).filter(IdarrAssetCache.asset_key == "show::someshow::2021").first() is not None
    # The distinct already-resolved (matched) sibling sharing title/year is untouched.
    assert test_db.query(IdarrAssetCache).filter(IdarrAssetCache.asset_key == "movie::someshow::2021::tmdb=999").first() is not None


def test_idarr_cache_stats_and_maintenance_prune_unmatched(client, test_db):
    matched = IdarrAssetCache(
        asset_key="movie::match::2021",
        title="Match",
        year=2021,
        asset_type="movie",
        tmdb_id=111,
        matched=True,
        payload_json="{}",
        last_checked_at=datetime.now(timezone.utc),
    )
    unmatched = IdarrAssetCache(
        asset_key="movie::unmatch::2021",
        title="Unmatch",
        year=2021,
        asset_type="movie",
        matched=False,
        payload_json="{}",
        last_checked_at=None,
    )
    test_db.add_all([matched, unmatched])
    test_db.commit()

    stats_response = client.get("/api/idarr/cache/stats", params={"sync_target_index": 0})
    assert stats_response.status_code == 200
    stats = stats_response.json()
    assert stats["total"] == 2
    assert stats["matched"] == 1
    assert stats["unmatched"] == 1
    assert stats["never_checked"] == 1

    prune_response = client.post(
        "/api/idarr/cache/maintenance",
        json={"action": "prune_unmatched", "sync_target_index": 0},
    )
    assert prune_response.status_code == 200
    payload = prune_response.json()
    assert payload["success"] is True
    assert payload["deleted"] == 1
    assert payload["remaining"] == 1


def test_idarr_cache_maintenance_removes_orphaned_pending_matches(client, test_db):
    """prune_unmatched (and the other cache deletes) must also drop the matching
    pending-match rows. Otherwise a ``pending::`` cache row is deleted while its pending
    match survives with no backing cache row, leaving the pending item with no
    ``source_filenames`` so "resolve and rename" silently no-ops."""
    config_response = client.post(
        "/api/idarr/",
        json={
            "sync_targets": [{"label": "Drive 1", "personal_drive_id": "folder-123", "source_dir": ""}],
            "tmdb_api_key": "",
        },
    )
    assert config_response.status_code == 200
    scope_token = str(client.get("/api/idarr/").json()["sync_targets"][0].get("scope_token") or "").strip()

    pending_key = f"pending::air::2023::scope={scope_token}" if scope_token else "pending::air::2023"
    test_db.add(
        IdarrPendingMatch(asset_key=pending_key, title="Air", year=2023, asset_type="pending")
    )
    test_db.add(
        IdarrAssetCache(
            asset_key=pending_key,
            title="Air",
            year=2023,
            asset_type="pending",
            matched=False,
            payload_json=json.dumps({"status": "not_found", "current_filenames": ["Air (2023) - logo.png"]}),
            last_checked_at=None,
        )
    )
    test_db.commit()

    prune_response = client.post(
        "/api/idarr/cache/maintenance",
        json={"action": "prune_unmatched", "sync_target_index": 0},
    )
    assert prune_response.status_code == 200
    assert prune_response.json()["deleted"] == 1

    assert test_db.query(IdarrAssetCache).filter(IdarrAssetCache.asset_key == pending_key).count() == 0
    # The orphaned pending match must be gone too, not left dangling.
    assert test_db.query(IdarrPendingMatch).filter(IdarrPendingMatch.asset_key == pending_key).count() == 0


def test_idarr_pending_matches_recovers_source_filenames_from_run_history(client, test_db):
    """When the backing ``pending::`` cache row is missing (e.g. pruned by cache
    maintenance), the pending list must still surface ``source_filenames`` by falling
    back to the most recent run's unmatched_items source_path, so "resolve and rename"
    works without first requiring a full run to recreate the cache row."""
    client.post(
        "/api/idarr/",
        json={
            "sync_targets": [{"label": "Drive 1", "personal_drive_id": "folder-123", "source_dir": ""}],
            "tmdb_api_key": "",
        },
    )
    scope_token = str(client.get("/api/idarr/").json()["sync_targets"][0].get("scope_token") or "").strip()

    pending_key = f"pending::air::2023::scope={scope_token}" if scope_token else "pending::air::2023"
    # Orphaned pending match: no cache row at all.
    test_db.add(
        IdarrPendingMatch(asset_key=pending_key, title="Air", year=2023, asset_type="pending")
    )
    test_db.add(
        IdarrRun(
            job_id=None,
            success=True,
            source_dir="/logos",
            destination_dir=None,
            scope_token=scope_token or None,
            stats_json="{}",
            details_json=json.dumps({
                "unmatched_items": [
                    {
                        "title": "Air",
                        "year": 2023,
                        "type": "pending",
                        "source_path": "/logos/Air (2023) - logo.png",
                        "match_reason": "ambiguous",
                    }
                ]
            }),
            warnings_json="[]",
            unmatched_count=1,
            completed_at=datetime.now(timezone.utc),
        )
    )
    test_db.commit()

    response = client.get("/api/idarr/pending-matches", params={"sync_target_index": 0})
    assert response.status_code == 200
    items = response.json()["items"]
    assert len(items) == 1
    assert items[0]["asset_key"] == pending_key
    assert items[0]["source_filenames"] == ["Air (2023) - logo.png"]


def test_idarr_cache_maintenance_purge_stale_rejects_invalid_days(client):
    response = client.post(
        "/api/idarr/cache/maintenance",
        json={"action": "purge_stale", "days": 0, "sync_target_index": 0},
    )
    assert response.status_code == 400
    assert response.json()["detail"] == "days must be >= 1"


def test_idarr_cache_maintenance_prune_targeted_by_title_and_asset_key(client, test_db):
    row_a = IdarrAssetCache(
        asset_key="collection::wizarding-world::n-a",
        title="Wizarding World Collection",
        year=None,
        asset_type="collection",
        tmdb_id=435,
        tvdb_id=None,
        imdb_id=None,
        matched=False,
        payload_json=json.dumps({"filename": "Wizarding World Collection.jpg"}),
        last_checked_at=datetime.now(timezone.utc),
    )
    row_b = IdarrAssetCache(
        asset_key="show::sample-show::2024",
        title="Sample Show",
        year=2024,
        asset_type="show",
        tmdb_id=9988,
        tvdb_id=5544,
        imdb_id="tt1234567",
        matched=True,
        payload_json="{}",
        last_checked_at=datetime.now(timezone.utc),
    )
    row_c = IdarrAssetCache(
        asset_key="movie::another::2020",
        title="Another Movie",
        year=2020,
        asset_type="movie",
        tmdb_id=777,
        tvdb_id=None,
        imdb_id="tt7654321",
        matched=False,
        payload_json="{}",
        last_checked_at=datetime.now(timezone.utc),
    )
    test_db.add_all([row_a, row_b, row_c])
    test_db.commit()

    response_search = client.post(
        "/api/idarr/cache/maintenance",
        json={"action": "prune_targeted", "title": "Wizarding World Collection", "sync_target_index": 0},
    )
    assert response_search.status_code == 200
    assert response_search.json()["deleted"] == 1

    response_partial_title = client.post(
        "/api/idarr/cache/maintenance",
        json={"action": "prune_targeted", "title": "Sample", "sync_target_index": 0},
    )
    assert response_partial_title.status_code == 200
    assert response_partial_title.json()["deleted"] == 0

    response_asset_key = client.post(
        "/api/idarr/cache/maintenance",
        json={"action": "prune_targeted", "asset_key": "show::sample-show::2024", "sync_target_index": 0},
    )
    assert response_asset_key.status_code == 200
    assert response_asset_key.json()["deleted"] == 1

    response_id = client.post(
        "/api/idarr/cache/maintenance",
        json={"action": "prune_targeted", "imdb_id": "tt7654321", "tmdb_id": 777, "sync_target_index": 0},
    )
    assert response_id.status_code == 200
    assert response_id.json()["deleted"] == 1

    remaining = test_db.query(IdarrAssetCache).count()
    assert remaining == 0


def test_idarr_cache_maintenance_prune_targeted_requires_criteria(client):
    response = client.post(
        "/api/idarr/cache/maintenance",
        json={"action": "prune_targeted", "sync_target_index": 0},
    )
    assert response.status_code == 400
    assert response.json()["detail"] == "Provide at least one criterion (title, asset_key, tmdb_id, tvdb_id, imdb_id)"


def test_idarr_last_run_returns_payload_when_present(client, test_db):
    run = IdarrRun(
        success=True,
        stats_json=json.dumps({"processed": 10}),
        details_json=json.dumps({"enriched_items": []}),
        warnings_json=json.dumps(["example warning"]),
        unmatched_count=2,
        completed_at=datetime.now(timezone.utc),
    )
    test_db.add(run)
    test_db.commit()

    response = client.get("/api/idarr/last-run", params={"sync_target_index": 0})
    assert response.status_code == 200
    data = response.json()
    assert data["stats"]["processed"] == 10
    assert data["unmatched_count"] == 2
    assert data["warnings"] == ["example warning"]


def test_idarr_revert_returns_404_when_no_runs(client):
    revert_response = client.post("/api/idarr/revert-latest", json={"dry_run": True, "sync_target_index": 0})
    assert revert_response.status_code == 404
    assert revert_response.json()["detail"] == "No IDarr run data available for revert"


# ---------------------------------------------------------------- what the pending routes ask TMDB


class _TmdbAnswer:
    def __init__(self, body, status=200):
        self.status_code, self._body = status, body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code}")

    def json(self):
        return self._body


def _fake_tmdb(monkeypatch, answers):
    """Stand in for TMDB: `answers` maps the end of an address to what it says (a body, a function of the params, or a whole answer). Returns the calls made."""
    calls = []

    def fake_get(url, params=None, timeout=None):
        calls.append((url, dict(params or {}), timeout))
        answer = _TmdbAnswer({}, status=404)
        for ending, body in answers.items():
            if url.endswith(ending):
                answer = body if isinstance(body, _TmdbAnswer) else _TmdbAnswer(body(params) if callable(body) else body)
        answer.request = SimpleNamespace(url=f"{url}?{urlencode(params or {})}")  # as the requests library hands it back
        return answer

    monkeypatch.setattr(requests, "get", fake_get)
    return calls


def _pending_movie(test_db, key="movie::incepshun::2010"):
    test_db.add(Setting(key="tmdb_api_key", value="tmdb-key"))
    test_db.add(IdarrPendingMatch(asset_key=key, title="Incepshun", year=2010, asset_type="movie"))
    test_db.commit()
    return key


def test_idarr_resolve_by_a_typed_tmdb_id_reads_the_title_from_tmdb(client, test_db, monkeypatch):
    key = _pending_movie(test_db)
    calls = _fake_tmdb(monkeypatch, {"/movie/27205": {"id": 27205, "title": "Inception", "release_date": "2010-07-15"}})

    response = client.post("/api/idarr/pending-matches/resolve", json={"asset_key": key, "action": "resolve", "tmdb_id": 27205, "sync_target_index": 0})

    assert response.status_code == 200
    assert calls == [("https://api.themoviedb.org/3/movie/27205", {"api_key": "tmdb-key"}, 10)]
    kept = json.loads(test_db.query(IdarrAssetCache).filter(IdarrAssetCache.tmdb_id == 27205).one().payload_json)
    assert (kept["canonical_title"], kept["canonical_year"]) == ("Inception", 2010)


def test_idarr_resolve_by_an_imdb_id_finds_the_title_on_tmdb(client, test_db, monkeypatch):
    key = _pending_movie(test_db)
    found = {"movie_results": [{"id": 27205, "title": "Inception", "release_date": "2010-07-15"}], "tv_results": []}
    calls = _fake_tmdb(monkeypatch, {"/find/tt1375666": found})

    response = client.post("/api/idarr/pending-matches/resolve", json={"asset_key": key, "action": "resolve", "imdb_id": "tt1375666", "sync_target_index": 0})

    assert response.status_code == 200
    assert calls == [("https://api.themoviedb.org/3/find/tt1375666", {"api_key": "tmdb-key", "external_source": "imdb_id"}, 10)]
    kept = json.loads(test_db.query(IdarrAssetCache).filter(IdarrAssetCache.imdb_id == "tt1375666").one().payload_json)
    assert (kept["canonical_title"], kept["canonical_year"]) == ("Inception", 2010)


def test_idarr_resolve_finds_by_the_imdb_id_first_and_takes_the_wanted_kind_first(client, test_db, monkeypatch):
    movie = {"id": 27205, "title": "Inception", "release_date": "2010-07-15"}
    show = {"id": 1399, "name": "Game of Thrones", "first_air_date": "2011-04-17"}
    cases = [  # the row's kind, the ids sent, what TMDB finds -> the find asked, the title kept
        ("movie", {"imdb_id": "tt0000001", "tvdb_id": 11}, [movie], [show], ("/find/tt0000001", "imdb_id"), ("Inception", 2010)),
        ("movie", {"tvdb_id": 12}, [movie], [show], ("/find/12", "tvdb_id"), ("Inception", 2010)),
        ("show", {"imdb_id": "tt0000003"}, [movie], [show], ("/find/tt0000003", "imdb_id"), ("Game of Thrones", 2011)),
        ("movie", {"imdb_id": "tt0000004"}, [], [show], ("/find/tt0000004", "imdb_id"), ("Game of Thrones", 2011)),  # none of the wanted kind: the other one's
        ("show", {"imdb_id": "tt0000005"}, [movie], [], ("/find/tt0000005", "imdb_id"), ("Inception", 2010)),
        ("movie", {"imdb_id": "tt0000006"}, [], [], ("/find/tt0000006", "imdb_id"), (None, None)),
    ]
    test_db.add(Setting(key="tmdb_api_key", value="tmdb-key"))
    for number, (kind, ids, movies, shows, (path, source), kept_as) in enumerate(cases):
        key = f"{kind}::incepshun {number}::2010"
        test_db.add(IdarrPendingMatch(asset_key=key, title=f"Incepshun {number}", year=2010, asset_type=kind))
        test_db.commit()
        calls = _fake_tmdb(monkeypatch, {path: {"movie_results": movies, "tv_results": shows}})

        response = client.post("/api/idarr/pending-matches/resolve", json={"asset_key": key, "action": "resolve", "sync_target_index": 0, **ids})

        assert response.status_code == 200
        assert calls == [(f"https://api.themoviedb.org/3{path}", {"api_key": "tmdb-key", "external_source": source}, 10)]
        by_id = IdarrAssetCache.imdb_id == ids["imdb_id"] if "imdb_id" in ids else IdarrAssetCache.tvdb_id == ids["tvdb_id"]
        kept = json.loads(test_db.query(IdarrAssetCache).filter(by_id).one().payload_json)
        assert (kept.get("canonical_title"), kept.get("canonical_year")) == kept_as


def test_idarr_resolve_goes_on_when_tmdb_does_not_answer(client, test_db, monkeypatch):
    key = _pending_movie(test_db)
    calls = _fake_tmdb(monkeypatch, {})  # every address is a 404

    response = client.post("/api/idarr/pending-matches/resolve", json={"asset_key": key, "action": "resolve", "tmdb_id": 27205, "sync_target_index": 0})

    assert response.status_code == 200 and len(calls) == 1
    assert "canonical_title" not in json.loads(test_db.query(IdarrAssetCache).filter(IdarrAssetCache.tmdb_id == 27205).one().payload_json)


def test_idarr_candidates_search_tmdb_and_read_each_hits_other_ids(client, test_db, monkeypatch):
    test_db.add(Setting(key="tmdb_api_key", value="tmdb-key"))
    test_db.commit()
    calls = _fake_tmdb(monkeypatch, {
        "/search/movie": {"results": [{"id": 27205, "title": "Inception", "release_date": "2010-07-15", "poster_path": "/in.jpg"}]},
        "/movie/27205/external_ids": {"imdb_id": "tt1375666", "tvdb_id": None},
    })

    response = client.post("/api/idarr/pending-matches/candidates", json={"title": "Inception", "year": 2010, "type": "movie", "sync_target_index": 0})

    assert response.status_code == 200
    assert calls == [
        ("https://api.themoviedb.org/3/search/movie", {"api_key": "tmdb-key", "query": "Inception", "include_adult": "false", "year": 2010}, 20),
        ("https://api.themoviedb.org/3/movie/27205/external_ids", {"api_key": "tmdb-key"}, 12),
    ]
    candidate = response.json()["candidates"][0]
    assert (candidate["tmdb_id"], candidate["imdb_id"], candidate["year"]) == (27205, "tt1375666", 2010)
    assert candidate["poster_url"] == "https://image.tmdb.org/t/p/w185/in.jpg"


def test_idarr_candidates_search_again_without_the_year_when_it_finds_nothing(client, test_db, monkeypatch):
    test_db.add(Setting(key="tmdb_api_key", value="tmdb-key"))
    test_db.commit()
    show = {"id": 1399, "name": "Game of Thrones", "first_air_date": "2011-04-17"}
    calls = _fake_tmdb(monkeypatch, {
        "/search/tv": lambda params: {"results": [] if "first_air_date_year" in params else [show]},
        "/tv/1399/external_ids": {"imdb_id": "tt0944947", "tvdb_id": 121361},
    })

    response = client.post("/api/idarr/pending-matches/candidates", json={"title": "Game of Thrones", "year": 2012, "type": "show", "sync_target_index": 0})

    assert response.status_code == 200
    search = {"api_key": "tmdb-key", "query": "Game of Thrones", "include_adult": "false"}
    assert calls == [
        ("https://api.themoviedb.org/3/search/tv", {**search, "first_air_date_year": 2012}, 20),
        ("https://api.themoviedb.org/3/search/tv", search, 20),
        ("https://api.themoviedb.org/3/tv/1399/external_ids", {"api_key": "tmdb-key"}, 12),
    ]
    candidate = response.json()["candidates"][0]
    assert (candidate["tmdb_id"], candidate["tvdb_id"], candidate["media_type"], candidate["poster_url"]) == (1399, 121361, "show", None)


def test_idarr_candidates_read_a_titles_other_ids_by_the_clients_rule(client, test_db, monkeypatch):
    test_db.add(Setting(key="tmdb_api_key", value="tmdb-key"))
    test_db.commit()
    cases = [  # what TMDB gives as other ids -> the ids the candidate is listed with
        ({"imdb_id": " tt0944947 ", "tvdb_id": "121361"}, ("tt0944947", 121361)),
        ({"imdb_id": "", "tvdb_id": 0}, (None, None)),
    ]
    for other_ids, listed in cases:
        _fake_tmdb(monkeypatch, {
            "/search/tv": {"results": [{"id": 1399, "name": "Game of Thrones", "first_air_date": "2011-04-17"}]},
            "/tv/1399/external_ids": other_ids,
        })

        response = client.post("/api/idarr/pending-matches/candidates", json={"title": "Game of Thrones", "year": 2011, "type": "show", "sync_target_index": 0})

        assert response.status_code == 200
        candidate = response.json()["candidates"][0]
        assert (candidate["imdb_id"], candidate["tvdb_id"]) == listed


def test_idarr_candidates_search_the_kind_asked_for_and_both_kinds_for_a_pending_title(client, test_db, monkeypatch):
    test_db.add(Setting(key="tmdb_api_key", value="tmdb-key"))
    test_db.commit()
    search = {"api_key": "tmdb-key", "query": "Heat", "include_adult": "false"}
    movie, show = ("/search/movie", {**search, "year": 1995}), ("/search/tv", {**search, "first_air_date_year": 1995})
    cases = [  # the type sent -> the searches asked; nothing is found, so one narrowed to a year is asked again without it
        ("collection", [("/search/collection", search)]),
        ("pending", [movie, ("/search/movie", search), show, ("/search/tv", search)]),
    ]
    for kind, searches in cases:
        calls = _fake_tmdb(monkeypatch, {"/search/movie": {"results": []}, "/search/tv": {"results": []}, "/search/collection": {"results": []}})

        response = client.post("/api/idarr/pending-matches/candidates", json={"title": "Heat", "year": 1995, "type": kind, "sync_target_index": 0})

        assert response.status_code == 200 and response.json()["candidates"] == []
        assert calls == [(f"https://api.themoviedb.org/3{path}", params, 20) for path, params in searches]


def test_idarr_candidates_list_nothing_when_the_search_without_the_year_fails(client, test_db, monkeypatch):
    test_db.add(Setting(key="tmdb_api_key", value="tmdb-key"))
    test_db.commit()
    asked = []

    def fake_get(url, params=None, timeout=None):
        asked.append(dict(params))
        return _TmdbAnswer({"results": []}) if "year" in params else _TmdbAnswer({}, status=500)

    monkeypatch.setattr(requests, "get", fake_get)

    response = client.post("/api/idarr/pending-matches/candidates", json={"title": "Heat", "year": 1995, "type": "movie", "sync_target_index": 0})

    assert response.status_code == 200 and response.json()["candidates"] == []
    assert ["year" in params for params in asked] == [True, False]


def test_idarr_candidates_say_so_when_tmdb_does_not_answer(client, test_db, monkeypatch):
    test_db.add(Setting(key="tmdb_api_key", value="tmdb-key"))
    test_db.commit()
    _fake_tmdb(monkeypatch, {})

    response = client.post("/api/idarr/pending-matches/candidates", json={"title": "Inception", "year": 2010, "type": "movie", "sync_target_index": 0})

    assert response.status_code == 502 and response.json()["detail"] == "TMDB candidate lookup failed: HTTP 404"


def test_idarr_candidates_list_a_hit_without_the_other_ids_tmdb_fails_to_give(client, test_db, monkeypatch):
    test_db.add(Setting(key="tmdb_api_key", value="tmdb-key"))
    test_db.commit()
    _fake_tmdb(monkeypatch, {
        "/search/movie": {"results": [{"id": 27205, "title": "Inception", "release_date": "2010-07-15"}]},
        "/movie/27205/external_ids": _TmdbAnswer({}, status=500),
    })

    response = client.post("/api/idarr/pending-matches/candidates", json={"title": "Inception", "year": 2010, "type": "movie", "sync_target_index": 0})

    assert response.status_code == 200
    candidate = response.json()["candidates"][0]
    assert (candidate["tmdb_id"], candidate["imdb_id"], candidate["tvdb_id"]) == (27205, None, None)


def test_idarr_candidates_are_none_when_the_search_without_the_year_fails(client, test_db, monkeypatch):
    test_db.add(Setting(key="tmdb_api_key", value="tmdb-key"))
    test_db.commit()
    calls = []

    def fake_get(url, params=None, timeout=None):
        calls.append(url)
        return _TmdbAnswer({"results": []}) if "first_air_date_year" in params else _TmdbAnswer({}, status=500)

    monkeypatch.setattr(requests, "get", fake_get)
    response = client.post("/api/idarr/pending-matches/candidates", json={"title": "Game of Thrones", "year": 2012, "type": "show", "sync_target_index": 0})

    assert response.status_code == 200 and response.json()["candidates"] == [] and len(calls) == 2


def test_idarr_candidates_note_a_key_tmdb_refuses(client, test_db, monkeypatch):
    test_db.add(Setting(key="tmdb_api_key", value="tmdb-key"))
    test_db.commit()
    rejected = []
    monkeypatch.setattr("services.rejected_keys.warn_rejected_key", lambda source, key, **kwargs: rejected.append((source, key)))
    _fake_tmdb(monkeypatch, {"/search/movie": _TmdbAnswer({}, status=401)})

    response = client.post("/api/idarr/pending-matches/candidates", json={"title": "Inception", "year": 2010, "type": "movie", "sync_target_index": 0})

    assert response.status_code == 502 and rejected == [("tmdb", "tmdb-key")]


def test_idarr_candidates_without_a_tmdb_key_say_where_to_add_one(client):
    response = client.post("/api/idarr/pending-matches/candidates", json={"title": "Heat", "year": 1995, "type": "movie", "sync_target_index": 0})

    assert response.status_code == 400
    assert response.json()["detail"] == "TMDB API key is not configured. Add it in Settings → General → API Keys."


def test_idarr_settings_are_saved_when_the_cleanup_after_the_save_fails(client, monkeypatch):
    import api.idarr as idarr_api

    def fails(db):
        raise RuntimeError("the cleanup failed")

    monkeypatch.setattr(idarr_api, "_run_prune_orphaned_scopes", fails)
    response = client.post("/api/idarr/", json={"sync_targets": [{"personal_drive_id": "drive-1", "source_dir": "/srv/posters"}]})

    assert response.status_code == 200 and response.json() == {"success": True}
    assert [target["personal_drive_id"] for target in client.get("/api/idarr/").json()["sync_targets"]] == ["drive-1"]
