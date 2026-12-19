"""Upload cache semantics: record trust/invalidation, editions (radarr upgrades,
reverts, multi-library), library keys, and rating-key re-add detection."""

import json
from pathlib import Path

from models.setting import Setting
from models.asset_upload import AssetUploadRecord
from services.asset_upload import AssetUploadService
from asset_upload_fakes import _FakePlexItem, _SimplePlex


def test_extract_edition_from_radarr_path_returns_edition_when_token_present():
    from modules.upload import _extract_edition_from_radarr_path

    assert _extract_edition_from_radarr_path("/movies/Aliens (1986) {edition-Extended Cut}/Aliens.mkv") == "Extended Cut"
    assert _extract_edition_from_radarr_path("/movies/Aliens (1986) {edition-Extended}/Aliens.mkv") == "Extended"
    assert _extract_edition_from_radarr_path("Aliens (1986) {EDITION-Director's Cut}/file.mkv") == "Director's Cut"


def test_extract_edition_from_radarr_path_returns_none_when_no_token():
    from modules.upload import _extract_edition_from_radarr_path

    assert _extract_edition_from_radarr_path("/movies/Aliens (1986)/Aliens.mkv") is None
    assert _extract_edition_from_radarr_path("") is None
    assert _extract_edition_from_radarr_path("   ") is None


def test_parse_arr_webhook_payload_captures_is_upgrade_and_movie_file_path():
    from modules.upload import _parse_arr_webhook_payload

    payload = {
        "eventType": "Download",
        "isUpgrade": True,
        "movie": {"title": "Aliens", "year": 1986, "tmdbId": 679, "imdbId": "tt0090605"},
        "movieFile": {"path": "/movies/Aliens (1986) {edition-Extended Cut}/Aliens.1986.mkv"},
    }
    result = _parse_arr_webhook_payload(payload)

    assert result["is_upgrade"] is True
    assert result["movie_file_path"] == "/movies/Aliens (1986) {edition-Extended Cut}/Aliens.1986.mkv"


def test_parse_arr_webhook_payload_is_upgrade_false_when_not_set():
    from modules.upload import _parse_arr_webhook_payload

    payload = {
        "eventType": "Download",
        "movie": {"title": "Aliens", "year": 1986, "tmdbId": 679},
    }
    result = _parse_arr_webhook_payload(payload)

    assert result["is_upgrade"] is False
    assert result["movie_file_path"] == ""


def test_parse_arr_webhook_payload_uses_relative_path_fallback():
    from modules.upload import _parse_arr_webhook_payload

    payload = {
        "eventType": "Download",
        "isUpgrade": True,
        "movie": {"title": "Aliens", "year": 1986, "tmdbId": 679},
        "movieFile": {"relativePath": "Aliens (1986) {edition-Extended}/Aliens.mkv"},
    }
    result = _parse_arr_webhook_payload(payload)

    assert result["is_upgrade"] is True
    assert result["movie_file_path"] == "Aliens (1986) {edition-Extended}/Aliens.mkv"


def test_parse_arr_webhook_payload_reads_sonarr_episode_files():
    """Sonarr names the file of a file import, every file of a finished download, and the files
    an upgrade replaced. They stay out of the dedupe identity, which keeps one job per season."""
    from modules.upload import _parse_arr_webhook_payload, _webhook_dedupe_identity, _webhook_dedupe_record

    series = {"eventType": "Download", "series": {"title": "The Institute", "year": 2025, "tvdbId": 451177}}
    one = _parse_arr_webhook_payload({
        **series,
        "isUpgrade": True,
        "episodes": [{"seasonNumber": 2, "episodeNumber": 3}],
        "episodeFile": {"relativePath": "Season 02/S02E03.mkv", "path": "/tv/The Institute (2025)/Season 02/S02E03.mkv"},
        "deletedFiles": [{"relativePath": "Season 02/old.mkv", "path": "/tv/The Institute (2025)/Season 02/old.mkv"}],
    })
    assert one["is_upgrade"] is True
    assert one["episode_files"] == ["/tv/The Institute (2025)/Season 02/S02E03.mkv"]
    assert one["replaced_episode_files"] == ["/tv/The Institute (2025)/Season 02/old.mkv"]

    pack = _parse_arr_webhook_payload({
        **series,
        "episodes": [{"seasonNumber": 2, "episodeNumber": 1}, {"seasonNumber": 2, "episodeNumber": 2}],
        "episodeFiles": [{"relativePath": "Season 02/S02E01.mkv"}, {"relativePath": "Season 02/S02E02.mkv"}],
    })
    assert pack["episode_files"] == ["Season 02/S02E01.mkv", "Season 02/S02E02.mkv"] and pack["is_upgrade"] is False

    bare = _parse_arr_webhook_payload({**series, "episodes": [{"seasonNumber": 2}]})
    assert bare["episode_files"] == [] and bare["replaced_episode_files"] == []
    assert _webhook_dedupe_identity(_webhook_dedupe_record(one)) == _webhook_dedupe_identity(_webhook_dedupe_record(pack))


def test_quoted_file_names_keeps_a_long_list_short():
    from modules.upload import _quoted_file_names

    assert _quoted_file_names(["/tv/Show/Season 02/S02E01.mkv"]) == "'S02E01.mkv'"
    assert _quoted_file_names([f"Season 02\\S02E0{n}.mkv" for n in range(1, 6)]) == "'S02E01.mkv', 'S02E02.mkv', 'S02E03.mkv' and 2 more"


def test_handle_radarr_upgrade_clears_cache_when_new_edition_detected(test_db, tmp_path):
    """Cache should be cleared when Radarr upgrade contains an edition not yet in the upload records."""
    (tmp_path / "Aliens (1986)").mkdir()
    poster = tmp_path / "Aliens (1986)" / "poster.jpg"
    poster.write_bytes(b"fake")

    from models.setting import upsert_setting as _upsert_setting
    _upsert_setting(test_db, "poster_destination", str(tmp_path))
    test_db.commit()

    record = AssetUploadRecord(
        file_path=str(poster),
        uploaded_to_libraries=json.dumps(["Movies"]),
        uploaded_to_library_keys=json.dumps(["abc123"]),
        uploaded_editions=json.dumps(["Extended"]),
        uploaded_media_types=json.dumps(["movies"]),
        file_hash=None,  # no hash: accepted as-is without comparison
    )
    test_db.add(record)
    test_db.commit()

    service = AssetUploadService(test_db)
    from modules.upload import _handle_radarr_upgrade_edition_check

    parsed_payload = {
        "source": "radarr",
        "is_upgrade": True,
        "movie_file_path": "/movies/Aliens (1986) {edition-Extended Cut}/Aliens.mkv",
        "year": 1986,
        "tmdb_id": 679,
        "tvdb_id": None,
        "imdb_id": "tt0090605",
    }

    _handle_radarr_upgrade_edition_check(service, parsed_payload, "movie", "Aliens")

    # DB record for this file should have been removed (cache cleared)
    remaining = test_db.query(AssetUploadRecord).filter(AssetUploadRecord.file_path == str(poster)).first()
    assert remaining is None
    # And matching is now constrained to the new edition so we wait for Plex to rescan.
    assert service._expected_edition == "Extended Cut"


def test_handle_radarr_upgrade_skips_clear_when_edition_already_cached(test_db, tmp_path):
    """Cache should NOT be cleared when the Radarr upgrade edition is already recorded."""
    (tmp_path / "Aliens (1986)").mkdir()
    poster = tmp_path / "Aliens (1986)" / "poster.jpg"
    poster.write_bytes(b"fake")

    from models.setting import upsert_setting as _upsert_setting
    _upsert_setting(test_db, "poster_destination", str(tmp_path))
    test_db.commit()

    record = AssetUploadRecord(
        file_path=str(poster),
        uploaded_to_libraries=json.dumps(["Movies"]),
        uploaded_to_library_keys=json.dumps(["abc123"]),
        uploaded_editions=json.dumps(["Extended Cut"]),
        uploaded_media_types=json.dumps(["movies"]),
        file_hash=None,  # no hash: accepted as-is without comparison
    )
    test_db.add(record)
    test_db.commit()

    service = AssetUploadService(test_db)
    from modules.upload import _handle_radarr_upgrade_edition_check

    parsed_payload = {
        "source": "radarr",
        "is_upgrade": True,
        "movie_file_path": "/movies/Aliens (1986) {edition-Extended Cut}/Aliens.mkv",
        "year": 1986,
        "tmdb_id": None,
        "tvdb_id": None,
        "imdb_id": None,
    }

    _handle_radarr_upgrade_edition_check(service, parsed_payload, "movie", "Aliens")

    # Record should still be present — same edition, no cache clear needed
    remaining = test_db.query(AssetUploadRecord).filter(AssetUploadRecord.file_path == str(poster)).first()
    assert remaining is not None
    assert "Extended Cut" in json.loads(remaining.uploaded_editions)


def _aliens_record(test_db, tmp_path, editions):
    from models.setting import upsert_setting as _upsert_setting

    (tmp_path / "Aliens (1986)").mkdir()
    poster = tmp_path / "Aliens (1986)" / "poster.jpg"
    poster.write_bytes(b"fake")
    _upsert_setting(test_db, "poster_destination", str(tmp_path))
    test_db.add(AssetUploadRecord(
        file_path=str(poster),
        uploaded_to_libraries=json.dumps(["Movies", "Movies 4K"]),
        uploaded_to_library_keys=json.dumps(["abc123", "def456"]),
        uploaded_editions=json.dumps(editions),
        uploaded_media_types=json.dumps(["movies"]),
        file_hash=None,
    ))
    test_db.commit()
    return poster


def _aliens_upgrade(new_file, replaced):
    return {"source": "radarr", "is_upgrade": True, "movie_file_path": new_file, "replaced_movie_files": replaced,
            "year": 1986, "tmdb_id": 679, "tvdb_id": None, "imdb_id": "tt0090605"}


def test_radarr_upgrade_reads_the_edition_change_from_the_replaced_file(test_db, tmp_path):
    """The record also covers the title's cut in another library, so it cannot say whether THIS
    instance's file changed edition. Radarr names the file it replaced, and that can."""
    from modules.upload import _handle_radarr_upgrade_edition_check

    poster = _aliens_record(test_db, tmp_path, ["Special Edition", "default_edition"])
    kept = lambda: test_db.query(AssetUploadRecord).filter(AssetUploadRecord.file_path == str(poster)).first() is not None  # noqa: E731

    # A plain 4K copy gets a better plain file; the Special Edition on record sits in the other library
    service = AssetUploadService(test_db)
    _handle_radarr_upgrade_edition_check(service, _aliens_upgrade(
        "/movies4k/Aliens (1986)/Aliens (1986) [Remux-2160p].mkv", ["/movies4k/Aliens (1986)/Aliens (1986) [WEBDL-2160p].mkv"]), "movie", "Aliens")
    assert kept() and service._expected_edition is None

    # Same edition before and after: nothing changed either
    service = AssetUploadService(test_db)
    _handle_radarr_upgrade_edition_check(service, _aliens_upgrade(
        "/m/Aliens (1986) {edition-Special Edition} [Remux-2160p].mkv", ["/m/Aliens (1986) {edition-special edition} [WEBDL-2160p].mkv"]), "movie", "Aliens")
    assert kept() and service._expected_edition is None

    # The plain 4K copy becomes a Special Edition: on record already, from the other library, yet new here
    service = AssetUploadService(test_db)
    _handle_radarr_upgrade_edition_check(service, _aliens_upgrade(
        "/m/Aliens (1986) {edition-Special Edition} [Remux-2160p].mkv", ["/m/Aliens (1986) [WEBDL-2160p].mkv"]), "movie", "Aliens")
    assert not kept() and service._expected_edition == "Special Edition"


def test_radarr_upgrade_that_drops_the_edition_waits_for_the_plain_item(test_db, tmp_path):
    from modules.upload import _handle_radarr_upgrade_edition_check

    poster = _aliens_record(test_db, tmp_path, ["Special Edition"])
    service = AssetUploadService(test_db)
    _handle_radarr_upgrade_edition_check(service, _aliens_upgrade(
        "/m/Aliens (1986) [Remux-2160p].mkv", ["/m/Aliens (1986) {edition-Special Edition} [WEBDL-2160p].mkv"]), "movie", "Aliens")
    assert test_db.query(AssetUploadRecord).filter(AssetUploadRecord.file_path == str(poster)).first() is None
    assert service._expected_edition == AssetUploadService.DEFAULT_EDITION_MOVIE


def test_radarr_webhook_payload_carries_the_replaced_files():
    from modules.upload import _parse_arr_webhook_payload

    parsed = _parse_arr_webhook_payload({
        "eventType": "Download", "isUpgrade": True,
        "movie": {"title": "Aliens", "year": 1986, "tmdbId": 679},
        "movieFile": {"relativePath": "Aliens (1986) [Remux-2160p].mkv", "path": "/m/Aliens (1986)/Aliens (1986) [Remux-2160p].mkv"},
        "deletedFiles": [{"relativePath": "Aliens (1986) [WEBDL-2160p].mkv", "path": "/m/Aliens (1986)/Aliens (1986) [WEBDL-2160p].mkv"}, "junk"],
    })
    assert parsed["replaced_movie_files"] == ["/m/Aliens (1986)/Aliens (1986) [WEBDL-2160p].mkv"]
    assert _parse_arr_webhook_payload({"eventType": "Download", "movie": {"title": "Aliens"}})["replaced_movie_files"] == []


def test_handle_radarr_upgrade_skips_action_when_no_edition_in_path(test_db, tmp_path):
    """When the upgrade path has no edition token it is a quality-only upgrade — cache is left alone."""
    (tmp_path / "Aliens (1986)").mkdir()
    poster = tmp_path / "Aliens (1986)" / "poster.jpg"
    poster.write_bytes(b"fake")

    from models.setting import upsert_setting as _upsert_setting
    _upsert_setting(test_db, "poster_destination", str(tmp_path))
    test_db.commit()

    record = AssetUploadRecord(
        file_path=str(poster),
        uploaded_to_libraries=json.dumps(["Movies"]),
        uploaded_to_library_keys=json.dumps(["abc123"]),
        uploaded_editions=json.dumps(["default_edition"]),
        uploaded_media_types=json.dumps(["movies"]),
        file_hash=None,
    )
    test_db.add(record)
    test_db.commit()

    service = AssetUploadService(test_db)
    from modules.upload import _handle_radarr_upgrade_edition_check

    parsed_payload = {
        "source": "radarr",
        "is_upgrade": True,
        "movie_file_path": "/movies/Aliens (1986)/Aliens.mkv",  # no {edition-*} token
        "year": 1986,
        "tmdb_id": None,
        "tvdb_id": None,
        "imdb_id": None,
    }

    _handle_radarr_upgrade_edition_check(service, parsed_payload, "movie", "Aliens")

    # Cache should be untouched — quality-only upgrade, same default_edition
    remaining = test_db.query(AssetUploadRecord).filter(AssetUploadRecord.file_path == str(poster)).first()
    assert remaining is not None
    assert "default_edition" in json.loads(remaining.uploaded_editions)


def test_handle_radarr_upgrade_clears_cache_when_edition_removed(test_db, tmp_path):
    """When a movie loses its edition (edition → no-edition), the cache should be cleared so that
    Plex's new no-edition library entry receives a poster upload."""
    (tmp_path / "Aliens (1986)").mkdir()
    poster = tmp_path / "Aliens (1986)" / "poster.jpg"
    poster.write_bytes(b"fake")

    from models.setting import upsert_setting as _upsert_setting
    _upsert_setting(test_db, "poster_destination", str(tmp_path))
    test_db.commit()

    # Cache records a prior upload for the edition version.
    record = AssetUploadRecord(
        file_path=str(poster),
        uploaded_to_libraries=json.dumps(["Movies"]),
        uploaded_to_library_keys=json.dumps(["abc123"]),
        uploaded_editions=json.dumps(["Extended Cut"]),  # real edition previously cached
        uploaded_media_types=json.dumps(["movies"]),
        file_hash=None,
    )
    test_db.add(record)
    test_db.commit()

    service = AssetUploadService(test_db)
    from modules.upload import _handle_radarr_upgrade_edition_check

    # New file path has no {edition-*} token — edition was removed.
    parsed_payload = {
        "source": "radarr",
        "is_upgrade": True,
        "movie_file_path": "/movies/Aliens (1986)/Aliens.1986.mkv",
        "year": 1986,
        "tmdb_id": 679,
        "tvdb_id": None,
        "imdb_id": "tt0090605",
    }

    _handle_radarr_upgrade_edition_check(service, parsed_payload, "movie", "Aliens")

    # DB record should have been cleared so the no-edition Plex entry gets a poster.
    remaining = test_db.query(AssetUploadRecord).filter(AssetUploadRecord.file_path == str(poster)).first()
    assert remaining is None
    # Matching now targets the no-edition item (waits for Plex to create it).
    assert service._expected_edition == AssetUploadService.DEFAULT_EDITION_MOVIE


def test_upload_asset_defers_until_expected_edition_present(test_db, monkeypatch):
    """An edition-change upgrade must not land the poster on the old-edition item:
    while only the old edition exists in Plex, matching defers (matched=False) so the
    webhook retries; once the new-edition item appears, it matches and uploads."""
    service = AssetUploadService(test_db)

    old = _SimplePlex("movie", "Aliens", key="100")
    old.editionTitle = "Theatrical"
    new = _SimplePlex("movie", "Aliens", key="200")
    new.editionTitle = "Extended Cut"

    movies_marker = object()
    index = {"movies": movies_marker, "shows": {}, "collections": {}}
    current_items: list = []

    monkeypatch.setattr(service, "_resolve_target_media_type", lambda *a, **k: ("movie", "id-match"))
    monkeypatch.setattr(service, "_asset_has_arr_availability", lambda *a, **k: (True, None))
    monkeypatch.setattr(
        service, "_resolve_index_candidates",
        lambda sub, *a, **k: list(current_items) if sub is movies_marker else [],
    )

    asset = {"media_key": "aliens", "path": "/x/aliens.jpg", "asset_type": "main",
             "display_name": "Aliens", "folder_year": 1986}

    service.set_expected_edition("Extended Cut")

    # Only the old edition present -> deferred (no match), so the webhook will retry.
    current_items = [old]
    uploaded, matched, *_ = service._upload_asset(asset, index, dry_run=True)
    assert matched is False
    assert uploaded == 0

    # New edition now scanned in -> matches and uploads (to the new item only).
    current_items = [old, new]
    uploaded, matched, *_ = service._upload_asset(asset, index, dry_run=True)
    assert matched is True
    assert uploaded == 1


def test_asset_upload_cache_trusts_record_without_hash(test_db, tmp_path):
    """Records with file_hash=None (e.g. inserted without a hash) should be trusted without comparison.

    The hash check is skipped when file_hash is NULL, so existing upload data is preserved
    and no spurious re-upload occurs.
    """
    file_path = tmp_path / "The Matrix (1999)" / "poster.jpg"
    file_path.parent.mkdir(parents=True, exist_ok=True)
    file_path.write_bytes(b"existing-poster-bytes")

    test_db.add(AssetUploadRecord(
        file_path=str(file_path),
        file_hash=None,  # no hash stored
        uploaded_to_libraries=json.dumps(["Movies"]),
        uploaded_to_library_keys=json.dumps(["serverid:/library/sections/1"]),
        uploaded_editions=json.dumps(["default_edition"]),
        uploaded_media_types=json.dumps(["movies"]),
    ))
    test_db.commit()

    service = AssetUploadService(test_db)

    record = service._get_uploaded_record(str(file_path))
    # Entry with no stored hash should be trusted; libraries/editions must be preserved.
    assert record["uploaded_to_libraries"] == ["Movies"]
    assert record["uploaded_to_library_keys"] == ["serverid:/library/sections/1"]
    assert record["uploaded_editions"] == ["default_edition"]
    assert record["uploaded_media_types"] == ["movies"]


def test_asset_upload_cache_invalidates_when_stored_signature_changes(test_db, tmp_path):
    """Cache entries with a stored file_hash must be invalidated when the file changes."""
    file_path = tmp_path / "Inception (2010)" / "poster.jpg"
    file_path.parent.mkdir(parents=True, exist_ok=True)
    file_path.write_bytes(b"original-bytes")

    # Compute hash for the original file and save it as a DB record.
    service_tmp = AssetUploadService(test_db)
    old_hash = service_tmp._compute_file_hash(str(file_path))
    assert old_hash is not None

    test_db.add(AssetUploadRecord(
        file_path=str(file_path),
        file_hash=old_hash,
        uploaded_to_libraries=json.dumps(["Movies"]),
        uploaded_to_library_keys=json.dumps(["serverid:/library/sections/1"]),
        uploaded_editions=json.dumps(["default_edition"]),
        uploaded_media_types=json.dumps(["movies"]),
    ))
    test_db.add(Setting(key="asset_upload_records_migrated", value="1"))
    test_db.commit()

    # Overwrite the file so the stored hash no longer matches.
    file_path.write_bytes(b"updated-poster-bytes-that-are-longer")

    service = AssetUploadService(test_db)

    record = service._get_uploaded_record(str(file_path))
    # Stored hash exists but mismatches → cache should be cleared.
    assert record["uploaded_to_libraries"] == []
    assert record["uploaded_to_library_keys"] == []
    assert record["uploaded_editions"] == []
    assert record["uploaded_media_types"] == []

    # Verify the new hash is different from the original.
    new_hash = service._compute_file_hash(str(file_path))
    assert new_hash is not None
    assert new_hash != old_hash


def test_asset_upload_cache_persist_prunes_missing_files_only(test_db, tmp_path):
    """Persist should keep DB records for existing files and prune stale missing-file records."""
    existing_file = tmp_path / "Inception (2010)" / "poster.jpg"
    existing_file.parent.mkdir(parents=True, exist_ok=True)
    existing_file.write_bytes(b"poster-bytes")

    missing_file = tmp_path / "Old Movie (2001)" / "poster.jpg"

    # Mark migration done so _ensure_migrated does not re-import.
    test_db.add(Setting(key="asset_upload_records_migrated", value="1"))

    def _add_records():
        for fp in [str(existing_file), str(missing_file)]:
            test_db.add(AssetUploadRecord(
                file_path=fp,
                file_hash=None,
                uploaded_to_libraries=json.dumps(["Plex"]),
                uploaded_to_library_keys=json.dumps([]),
                uploaded_editions=json.dumps(["default_edition"]),
                uploaded_media_types=json.dumps(["movies"]),
            ))
        test_db.commit()

    _add_records()

    # _clear_upload_cache should delete all records regardless of file existence.
    service = AssetUploadService(test_db)
    service._clear_upload_cache()

    remaining = test_db.query(AssetUploadRecord).all()
    assert len(remaining) == 0

    # Re-seed and verify _persist_upload_cache keeps existing and prunes missing.
    _add_records()

    service2 = AssetUploadService(test_db)
    service2._mark_uploaded(str(existing_file), library_name="Plex", edition_title="default_edition", media_type="movies")
    service2._persist_upload_cache()

    paths_in_db = {r.file_path for r in test_db.query(AssetUploadRecord).all()}
    assert str(existing_file) in paths_in_db
    assert str(missing_file) not in paths_in_db


def test_movie_cache_uses_library_keys_not_legacy_library_name(test_db):
    """Legacy cache names should not suppress uploads when stable library keys are available."""
    service = AssetUploadService(test_db)
    asset = {
        "media_key": "startrek",
        "path": "/tmp/posters/Star Trek/poster.jpg",
        "display_name": "Star Trek",
        "asset_type": "main",
    }
    index = {
        "movies": {
            "startrek": [
                _FakePlexItem(
                    "movie",
                    "Star Trek",
                    2009,
                    "Movies",
                    section_id=1,
                    server_id="plex-a",
                    rating_key="rk-1",
                ),
                _FakePlexItem(
                    "movie",
                    "Star Trek",
                    2009,
                    "Movies",
                    section_id=2,
                    server_id="plex-a",
                    rating_key="rk-2",
                ),
            ]
        },
        "shows": {},
        "collections": {},
    }

    test_db.add(Setting(key="asset_upload_records_migrated", value="1"))
    test_db.add(AssetUploadRecord(
        file_path=asset["path"],
        file_hash=None,
        uploaded_to_libraries=json.dumps(["Movies"]),
        uploaded_to_library_keys=json.dumps([]),
        uploaded_editions=json.dumps([]),
        uploaded_media_types=json.dumps(["movies"]),
    ))
    test_db.commit()

    outcome = service._upload_asset(
        asset,
        index,
        dry_run=True,
    )

    assert outcome.uploaded == 2
    assert outcome.matched is True
    assert outcome.plex_targets == 2
    assert outcome.media_counts["movies"] == 2


def test_movie_default_edition_cache_is_scoped_per_library_key(test_db):
    """Default-edition cache should not suppress uploads to a different Plex library key."""
    service = AssetUploadService(test_db)
    asset = {
        "media_key": "duallibmovie",
        "path": "/tmp/posters/Dual Lib Movie/poster.jpg",
        "display_name": "Dual Lib Movie",
        "asset_type": "main",
    }
    index = {
        "movies": {
            "duallibmovie": [
                _FakePlexItem(
                    "movie",
                    "Dual Lib Movie",
                    2026,
                    "Movies",
                    section_id=1,
                    server_id="plex-a",
                    rating_key="rk-1",
                ),
                _FakePlexItem(
                    "movie",
                    "Dual Lib Movie",
                    2026,
                    "4k Movies",
                    section_id=20,
                    server_id="plex-a",
                    rating_key="rk-20",
                ),
            ]
        },
        "shows": {},
        "collections": {},
    }

    test_db.add(Setting(key="asset_upload_records_migrated", value="1"))
    test_db.add(AssetUploadRecord(
        file_path=asset["path"],
        file_hash=None,
        uploaded_to_libraries=json.dumps(["Movies"]),
        uploaded_to_library_keys=json.dumps(["plex-a:1"]),
        uploaded_editions=json.dumps(["default_edition"]),
        uploaded_media_types=json.dumps(["movies"]),
    ))
    test_db.commit()

    outcome = service._upload_asset(
        asset,
        index,
        dry_run=True,
        media_type_filter="movie",
    )

    assert outcome.uploaded == 1
    assert outcome.matched is True
    assert outcome.plex_targets == 2
    assert outcome.media_counts["movies"] == 1


def test_is_single_target_fully_cached_movie_requires_all_library_keys(test_db):
    """Webhook cache gate should require movie cache coverage for every matched library key."""
    service = AssetUploadService(test_db)
    asset = {
        "media_key": "duallibmovie",
        "path": "/tmp/posters/Dual Lib Movie/poster.jpg",
        "display_name": "Dual Lib Movie",
        "asset_type": "main",
        "season_number": None,
    }
    index = {
        "movies": {
            "duallibmovie": [
                _FakePlexItem(
                    "movie",
                    "Dual Lib Movie",
                    2026,
                    "Movies",
                    section_id=1,
                    server_id="plex-a",
                    rating_key="rk-1",
                ),
                _FakePlexItem(
                    "movie",
                    "Dual Lib Movie",
                    2026,
                    "4k Movies",
                    section_id=20,
                    server_id="plex-a",
                    rating_key="rk-20",
                ),
            ]
        },
        "shows": {},
        "collections": {},
    }

    test_db.add(Setting(key="asset_upload_records_migrated", value="1"))
    test_db.add(AssetUploadRecord(
        file_path=asset["path"],
        file_hash=None,
        uploaded_to_libraries=json.dumps(["Movies"]),
        uploaded_to_library_keys=json.dumps(["plex-a:1"]),
        uploaded_editions=json.dumps(["default_edition"]),
        uploaded_media_types=json.dumps(["movies"]),
    ))
    test_db.commit()

    fully_cached = service._is_asset_fully_cached_for_targets(
        asset,
        index=index,
        media_type_filter="movie",
        arr_availability={"movies": {}, "shows": {}},
    )

    assert fully_cached is False


def test_mark_uploaded_persists_library_key(test_db, tmp_path):
    """Uploader cache should persist stable library identity keys when available."""
    file_path = tmp_path / "The Matrix (1999)" / "poster.jpg"
    file_path.parent.mkdir(parents=True, exist_ok=True)
    file_path.write_bytes(b"poster")

    service = AssetUploadService(test_db)
    service._mark_uploaded(
        str(file_path),
        library_name="Movies",
        library_key="plex-main:1",
        edition_title="default_edition",
        media_type="movies",
    )
    service._persist_upload_cache()

    record = test_db.query(AssetUploadRecord).filter(AssetUploadRecord.file_path == str(file_path)).first()
    assert record is not None
    assert json.loads(record.uploaded_to_libraries) == ["Movies"]
    assert json.loads(record.uploaded_to_library_keys) == ["plex-main:1"]


def test_movie_reverted_edition_reuploads_and_prunes_stale(test_db, tmp_path):
    """A movie reverted from a special edition back to default re-uploads and drops the stale edition."""
    file_path = tmp_path / "Movie X (2020)" / "poster.jpg"
    file_path.parent.mkdir(parents=True, exist_ok=True)
    file_path.write_bytes(b"x")

    service = AssetUploadService(test_db)
    asset = {
        "media_key": "moviex",
        "path": str(file_path),
        "display_name": "Movie X",
        "asset_type": "main",
        "folder_year": 2020,
    }
    # Live Plex item is default edition (no editionTitle).
    index = {
        "movies": {"moviex": [_FakePlexItem("movie", "Movie X", 2020, "Movies", section_id=1, server_id="plex-a", rating_key="rk-1")]},
        "shows": {},
        "collections": {},
    }
    test_db.add(AssetUploadRecord(
        file_path=str(file_path),
        file_hash=None,
        uploaded_to_libraries=json.dumps(["Movies"]),
        uploaded_to_library_keys=json.dumps(["plex-a:1"]),
        uploaded_to_rating_keys=json.dumps(["rk-1"]),
        uploaded_editions=json.dumps(["default_edition", "Extended Cut"]),
        uploaded_media_types=json.dumps(["movies"]),
    ))
    test_db.commit()

    uploaded, *_rest = service._upload_asset(asset, index, dry_run=False, media_type_filter="movie")

    assert uploaded == 1
    record = test_db.query(AssetUploadRecord).filter(AssetUploadRecord.file_path == str(file_path)).first()
    assert json.loads(record.uploaded_editions) == ["default_edition"]


def test_movie_multi_library_editions_not_treated_as_stale(test_db, tmp_path):
    """Editions still present across libraries must not trigger a spurious re-upload."""
    file_path = tmp_path / "Movie X (2020)" / "poster.jpg"
    file_path.parent.mkdir(parents=True, exist_ok=True)
    file_path.write_bytes(b"x")

    service = AssetUploadService(test_db)
    asset = {
        "media_key": "moviex",
        "path": str(file_path),
        "display_name": "Movie X",
        "asset_type": "main",
        "folder_year": 2020,
    }
    default_item = _FakePlexItem("movie", "Movie X", 2020, "Movies", section_id=1, server_id="plex-a", rating_key="rk-1")
    extended_item = _FakePlexItem("movie", "Movie X", 2020, "4k Movies", section_id=2, server_id="plex-a", rating_key="rk-2")
    extended_item.editionTitle = "Extended Cut"
    index = {"movies": {"moviex": [default_item, extended_item]}, "shows": {}, "collections": {}}

    test_db.add(AssetUploadRecord(
        file_path=str(file_path),
        file_hash=None,
        uploaded_to_libraries=json.dumps(["Movies", "4k Movies"]),
        uploaded_to_library_keys=json.dumps(["plex-a:1", "plex-a:2"]),
        uploaded_to_rating_keys=json.dumps(["rk-1", "rk-2"]),
        uploaded_editions=json.dumps(["default_edition", "Extended Cut"]),
        uploaded_media_types=json.dumps(["movies"]),
    ))
    test_db.commit()

    uploaded, *_rest = service._upload_asset(asset, index, dry_run=False, media_type_filter="movie")

    assert uploaded == 0  # both editions still live and cached — nothing to do
    record = test_db.query(AssetUploadRecord).filter(AssetUploadRecord.file_path == str(file_path)).first()
    assert set(json.loads(record.uploaded_editions)) == {"default_edition", "Extended Cut"}


def test_two_libraries_one_edition_changes_reuploads_both(test_db, tmp_path):
    """When one library's edition changes, the flat-set cache re-syncs the whole movie:
    both libraries get the (identical) poster re-applied and the cache reflects live editions."""
    file_path = tmp_path / "Movie X (2020)" / "poster.jpg"
    file_path.parent.mkdir(parents=True, exist_ok=True)
    file_path.write_bytes(b"x")

    service = AssetUploadService(test_db)
    asset = {
        "media_key": "moviex",
        "path": str(file_path),
        "display_name": "Movie X",
        "asset_type": "main",
        "folder_year": 2020,
    }
    # Library A used to be default; it is now "Director's Cut". Library B is unchanged.
    changed_item = _FakePlexItem("movie", "Movie X", 2020, "Movies", section_id=1, server_id="plex-a", rating_key="rk-1")
    changed_item.editionTitle = "Director's Cut"
    unchanged_item = _FakePlexItem("movie", "Movie X", 2020, "4k Movies", section_id=2, server_id="plex-a", rating_key="rk-2")
    unchanged_item.editionTitle = "Extended Cut"
    index = {"movies": {"moviex": [changed_item, unchanged_item]}, "shows": {}, "collections": {}}

    test_db.add(AssetUploadRecord(
        file_path=str(file_path),
        file_hash=None,
        uploaded_to_libraries=json.dumps(["Movies", "4k Movies"]),
        uploaded_to_library_keys=json.dumps(["plex-a:1", "plex-a:2"]),
        uploaded_to_rating_keys=json.dumps(["rk-1", "rk-2"]),
        uploaded_editions=json.dumps(["default_edition", "Extended Cut"]),
        uploaded_media_types=json.dumps(["movies"]),
    ))
    test_db.commit()

    uploaded, *_rest = service._upload_asset(asset, index, dry_run=False, media_type_filter="movie")

    # The vanished "default_edition" triggers a whole-movie re-sync, so both items are
    # re-applied (the unchanged library redundantly but harmlessly — same poster).
    assert uploaded == 2
    record = test_db.query(AssetUploadRecord).filter(AssetUploadRecord.file_path == str(file_path)).first()
    assert set(json.loads(record.uploaded_editions)) == {"Director's Cut", "Extended Cut"}


def test_movie_reverted_edition_dry_run_preserves_cache(test_db, tmp_path):
    """Dry run reports the re-upload but must not delete the cache record."""
    file_path = tmp_path / "Movie X (2020)" / "poster.jpg"
    file_path.parent.mkdir(parents=True, exist_ok=True)
    file_path.write_bytes(b"x")

    service = AssetUploadService(test_db)
    asset = {
        "media_key": "moviex",
        "path": str(file_path),
        "display_name": "Movie X",
        "asset_type": "main",
        "folder_year": 2020,
    }
    index = {
        "movies": {"moviex": [_FakePlexItem("movie", "Movie X", 2020, "Movies", section_id=1, server_id="plex-a", rating_key="rk-1")]},
        "shows": {},
        "collections": {},
    }
    test_db.add(AssetUploadRecord(
        file_path=str(file_path),
        file_hash=None,
        uploaded_to_libraries=json.dumps(["Movies"]),
        uploaded_to_library_keys=json.dumps(["plex-a:1"]),
        uploaded_to_rating_keys=json.dumps(["rk-1"]),
        uploaded_editions=json.dumps(["default_edition", "Extended Cut"]),
        uploaded_media_types=json.dumps(["movies"]),
    ))
    test_db.commit()

    uploaded, *_rest = service._upload_asset(asset, index, dry_run=True, media_type_filter="movie")

    assert uploaded == 1  # would re-upload
    record = test_db.query(AssetUploadRecord).filter(AssetUploadRecord.file_path == str(file_path)).first()
    assert record is not None  # dry run did not delete the record


def test_mark_uploaded_persists_rating_key(test_db, tmp_path):
    """Uploader cache should persist the Plex ratingKey the file was applied to."""
    file_path = tmp_path / "The Matrix (1999)" / "poster.jpg"
    file_path.parent.mkdir(parents=True, exist_ok=True)
    file_path.write_bytes(b"poster")

    service = AssetUploadService(test_db)
    service._mark_uploaded(
        str(file_path),
        library_name="Movies",
        library_key="plex-main:1",
        media_type="movies",
        rating_key="rk-42",
    )

    record = test_db.query(AssetUploadRecord).filter(AssetUploadRecord.file_path == str(file_path)).first()
    assert record is not None
    assert json.loads(record.uploaded_to_rating_keys) == ["rk-42"]


def _readded_movie_index(rating_key: str) -> dict:
    return {
        "movies": {
            "duallibmovie": [
                _FakePlexItem(
                    "movie",
                    "Dual Lib Movie",
                    2026,
                    "Movies",
                    section_id=1,
                    server_id="plex-a",
                    rating_key=rating_key,
                ),
            ]
        },
        "shows": {},
        "collections": {},
    }


def _seed_movie_record(test_db, file_path, *, rating_keys):
    test_db.add(AssetUploadRecord(
        file_path=str(file_path),
        file_hash=None,
        uploaded_to_libraries=json.dumps(["Movies"]),
        uploaded_to_library_keys=json.dumps(["plex-a:1"]),
        uploaded_to_rating_keys=json.dumps(rating_keys),
        uploaded_editions=json.dumps(["default_edition"]),
        uploaded_media_types=json.dumps(["movies"]),
    ))
    test_db.commit()


def test_readded_movie_with_new_rating_key_is_reuploaded(test_db, tmp_path):
    """A library-cached movie whose Plex ratingKey changed (deleted + re-added) re-uploads."""
    file_path = tmp_path / "Dual Lib Movie (2026)" / "poster.jpg"
    file_path.parent.mkdir(parents=True, exist_ok=True)
    file_path.write_bytes(b"poster")

    service = AssetUploadService(test_db)
    asset = {
        "media_key": "duallibmovie",
        "path": str(file_path),
        "display_name": "Dual Lib Movie",
        "asset_type": "main",
        "folder_year": 2026,
    }
    _seed_movie_record(test_db, file_path, rating_keys=["rk-OLD"])

    uploaded, matched, *_rest = service._upload_asset(
        asset,
        _readded_movie_index("rk-NEW"),
        dry_run=False,
        media_type_filter="movie",
    )

    assert uploaded == 1
    assert matched is True
    record = test_db.query(AssetUploadRecord).filter(AssetUploadRecord.file_path == str(file_path)).first()
    assert "rk-NEW" in json.loads(record.uploaded_to_rating_keys)


def test_unchanged_rating_key_movie_is_skipped(test_db, tmp_path):
    """A library-cached movie whose ratingKey is unchanged is still skipped."""
    file_path = tmp_path / "Dual Lib Movie (2026)" / "poster.jpg"
    file_path.parent.mkdir(parents=True, exist_ok=True)
    file_path.write_bytes(b"poster")

    service = AssetUploadService(test_db)
    asset = {
        "media_key": "duallibmovie",
        "path": str(file_path),
        "display_name": "Dual Lib Movie",
        "asset_type": "main",
        "folder_year": 2026,
    }
    _seed_movie_record(test_db, file_path, rating_keys=["rk-1"])

    uploaded, *_rest = service._upload_asset(
        asset,
        _readded_movie_index("rk-1"),
        dry_run=False,
        media_type_filter="movie",
    )

    assert uploaded == 0


def test_legacy_record_backfills_rating_key_without_reupload(test_db, tmp_path):
    """A legacy record with no rating keys establishes a baseline (backfill) without re-uploading."""
    file_path = tmp_path / "Dual Lib Movie (2026)" / "poster.jpg"
    file_path.parent.mkdir(parents=True, exist_ok=True)
    file_path.write_bytes(b"poster")

    service = AssetUploadService(test_db)
    asset = {
        "media_key": "duallibmovie",
        "path": str(file_path),
        "display_name": "Dual Lib Movie",
        "asset_type": "main",
        "folder_year": 2026,
    }
    _seed_movie_record(test_db, file_path, rating_keys=[])

    uploaded, *_rest = service._upload_asset(
        asset,
        _readded_movie_index("rk-1"),
        dry_run=False,
        media_type_filter="movie",
    )

    assert uploaded == 0  # baseline run does not re-upload existing items
    record = test_db.query(AssetUploadRecord).filter(AssetUploadRecord.file_path == str(file_path)).first()
    assert json.loads(record.uploaded_to_rating_keys) == ["rk-1"]


def test_is_asset_fully_cached_returns_false_when_rating_key_changed(test_db, tmp_path):
    """Webhook cache gate should treat a re-added item (new ratingKey) as not cached."""
    file_path = tmp_path / "Dual Lib Movie (2026)" / "poster.jpg"
    file_path.parent.mkdir(parents=True, exist_ok=True)
    file_path.write_bytes(b"poster")

    service = AssetUploadService(test_db)
    asset = {
        "media_key": "duallibmovie",
        "path": str(file_path),
        "display_name": "Dual Lib Movie",
        "asset_type": "main",
        "season_number": None,
        "folder_year": 2026,
    }
    _seed_movie_record(test_db, file_path, rating_keys=["rk-OLD"])

    assert service._is_asset_fully_cached_for_targets(
        asset,
        index=_readded_movie_index("rk-NEW"),
        media_type_filter="movie",
        arr_availability={"movies": {}, "shows": {}},
    ) is False

    service.invalidate_record_cache()
    assert service._is_asset_fully_cached_for_targets(
        asset,
        index=_readded_movie_index("rk-OLD"),
        media_type_filter="movie",
        arr_availability={"movies": {}, "shows": {}},
    ) is True


def _series_show_poster_status(service, asset, index, arr=None):
    """Drive is_series_show_poster_cached with stubbed context and return the recorded reason."""
    service._prepare_upload_context = lambda *a, **k: (None, Path("/tmp"), index, [])
    service._get_local_assets = lambda *a, **k: [asset]
    service._select_local_assets_for_target = lambda assets, **k: assets
    service._get_arr_availability_index = lambda *a, **k: arr or {}
    service.is_series_show_poster_cached(title="Chicago Fire", year=2012, tvdb_id=258541)
    return service._series_show_poster_status


def test_series_show_poster_status_detects_re_added(test_db, tmp_path):
    """When the show was removed and re-added in Plex (new ratingKey), the status is 're_added'."""
    file_path = tmp_path / "Chicago Fire (2012)" / "poster.jpg"
    file_path.parent.mkdir(parents=True, exist_ok=True)
    file_path.write_bytes(b"x")
    asset = {
        "media_key": "chicagofire",
        "path": str(file_path),
        "display_name": "Chicago Fire",
        "asset_type": "main",
        "season_number": None,
        "folder_year": 2012,
    }
    index = {
        "movies": {},
        "shows": {"chicagofire": [_FakePlexItem("show", "Chicago Fire", 2012, "TV Shows", section_id=1, server_id="plex-a", rating_key="rk-NEW")]},
        "collections": {},
    }
    test_db.add(AssetUploadRecord(
        file_path=str(file_path),
        file_hash=None,
        uploaded_to_libraries=json.dumps(["TV Shows"]),
        uploaded_to_library_keys=json.dumps(["plex-a:1"]),
        uploaded_to_rating_keys=json.dumps(["rk-OLD"]),
        uploaded_editions=json.dumps([]),
        uploaded_media_types=json.dumps(["shows"]),
    ))
    test_db.commit()

    service = AssetUploadService(test_db)
    assert _series_show_poster_status(service, asset, index) == "re_added"


def test_series_show_poster_status_not_uploaded_without_record(test_db, tmp_path):
    """With no prior upload record, the status is 'not_uploaded' (not the re-add reason)."""
    file_path = tmp_path / "Chicago Fire (2012)" / "poster.jpg"
    file_path.parent.mkdir(parents=True, exist_ok=True)
    file_path.write_bytes(b"x")
    asset = {
        "media_key": "chicagofire",
        "path": str(file_path),
        "display_name": "Chicago Fire",
        "asset_type": "main",
        "season_number": None,
        "folder_year": 2012,
    }
    index = {
        "movies": {},
        "shows": {"chicagofire": [_FakePlexItem("show", "Chicago Fire", 2012, "TV Shows", section_id=1, server_id="plex-a", rating_key="rk-NEW")]},
        "collections": {},
    }

    service = AssetUploadService(test_db)
    assert _series_show_poster_status(service, asset, index) == "not_uploaded"


# ── the server-poster ledger: a cached poster is still checked against the server ─────────
class _FakeJellyfin:
    """A Jellyfin-flavoured client: uploads change the image tag the listing shows."""
    server_type = "jellyfin"
    instance_name = "JF"
    server_id = "jf-1"

    def __init__(self):
        self.tag = "t1"
        self.uploads = 0
        self.primary_size = None  # what /Items/{id}/Images reports for the Primary image
        self.size_lookups = 0

    def upload_image(self, item, kind, path):
        self.uploads += 1
        self.tag = f"t{self.uploads + 1}"
        return True

    def get_item(self, item_id):
        return _tagged(item_id, self.tag)

    def poster_image_size(self, item):
        self.size_lookups += 1
        return self.primary_size


def _tagged(item_id, tag):
    item = _SimplePlex("movie", "Jelly", key=item_id)
    item.native = {"ImageTags": {"Primary": tag}}
    return item


def _cached_movie_service(test_db, monkeypatch, item):
    """One service per run with the index resolution stubbed, as a real run would build it."""
    marker = object()
    index = {"movies": marker, "shows": {}, "collections": {}}

    def service():
        svc = AssetUploadService(test_db)
        monkeypatch.setattr(svc, "_resolve_target_media_type", lambda *a, **k: ("movie", "id-match"))
        monkeypatch.setattr(svc, "_asset_has_arr_availability", lambda *a, **k: (True, None))
        monkeypatch.setattr(svc, "_resolve_index_candidates", lambda sub, *a, **k: [item] if sub is marker else [])
        return svc
    return service, index


def test_plex_check_reads_the_listing_lock_and_asks_only_when_unlocked(test_db, tmp_path, monkeypatch):
    """Plex keeps no ledger rows. A locked poster field in the listing means a chosen poster
    and costs nothing; an unlocked or unknown one costs one posters lookup per run, where any
    upload stands and a provider image goes up again. Dry runs report without uploading."""
    from models.server_poster import ServerPoster
    from asset_upload_fakes import _WRAP_CLIENT, uploads

    poster = tmp_path / "The Matrix (1999)" / "poster.jpg"
    poster.parent.mkdir()
    poster.write_bytes(b"matrix-poster")
    monkeypatch.setattr(_WRAP_CLIENT, "instance_name", "Plex")
    item = _SimplePlex("movie", "The Matrix", key="100")
    item.thumb_path = "/library/metadata/100/thumb/1"
    lookups = []
    selected = {"key": "upload://posters/anything-uploaded"}
    monkeypatch.setattr(_WRAP_CLIENT, "selected_poster_key", lambda it: lookups.append(it.item_id) or selected["key"])
    service, index = _cached_movie_service(test_db, monkeypatch, item)
    asset = {"media_key": "matrix", "path": str(poster), "asset_type": "main", "display_name": "The Matrix", "folder_year": 1999}
    before = len(uploads("100"))

    assert service()._upload_asset(asset, index, dry_run=False)[0] == 1
    assert test_db.query(ServerPoster).count() == 0  # Plex: nothing to remember
    # Lock unknown (the fake lists no fields): one lookup per run, the upload stands.
    assert service()._upload_asset(asset, index, dry_run=False)[0] == 0 and lookups == ["100"]
    assert service()._upload_asset(asset, index, dry_run=False)[0] == 0 and lookups == ["100", "100"]
    # Locked in the listing: no lookup at all, whatever Kometa or a metadata refresh did to the thumb.
    item.thumb_locked = True
    item.thumb_path = "/library/metadata/100/thumb/2"
    assert service()._upload_asset(asset, index, dry_run=False)[0] == 0 and lookups == ["100", "100"]
    # Unlocked: Plex is asked; a provider image means the poster was reset → up again.
    item.thumb_locked = False
    selected["key"] = "metadata://posters/tmdb"
    assert service()._upload_asset(asset, index, dry_run=False)[0] == 1 and lookups == ["100", "100", "100"]
    assert len(uploads("100")) == before + 2 and test_db.query(ServerPoster).count() == 0
    # Dry run: reports the loss, uploads nothing.
    assert service()._upload_asset(asset, index, dry_run=True)[0] == 1 and len(uploads("100")) == before + 2
    # Plex cannot say which poster is selected: left alone.
    selected["key"] = ""
    assert service()._upload_asset(asset, index, dry_run=False)[0] == 0


def test_seasons_are_listed_once_per_library(test_db, monkeypatch):
    """The first show of a library pulls every season of that library in one request; the
    other shows of the library are served from it, and a show the listing missed falls back."""
    from asset_upload_fakes import _WRAP_CLIENT

    shows = [_SimplePlex("show", f"Show {n}", key=str(n)) for n in (1, 2, 3)]
    for show in shows:
        show.library_key = "srv:/library/sections/2"
    listed = []
    def library_seasons(library_key):
        listed.append(library_key)
        out = []
        for show_id in ("1", "2"):
            for index in (2, 1):
                season = _SimplePlex("season", f"Season {index}", key=f"{show_id}-{index}")
                season.parent_id = show_id
                season.index = index
                out.append(season)
        return out
    per_show = []
    monkeypatch.setattr(_WRAP_CLIENT, "get_library_seasons", library_seasons)
    monkeypatch.setattr(_WRAP_CLIENT, "get_seasons", lambda show: per_show.append(show.item_id) or [])
    service = AssetUploadService(test_db)
    assert [s.index for s in service._seasons_for_show(shows[0])] == [1, 2]
    assert [s.index for s in service._seasons_for_show(shows[1])] == [1, 2]
    assert listed == ["srv:/library/sections/2"] and per_show == []
    assert service._seasons_for_show(shows[2]) == [] and per_show == ["3"]  # not in the listing: its own request, once
    assert service._seasons_for_show(shows[2]) == [] and per_show == ["3"]


def test_a_single_title_asks_for_its_own_seasons_only(test_db, monkeypatch):
    """A webhook or single upload covers one show: its seasons and their poster locks are
    fetched for that show alone, never for the whole library."""
    from asset_upload_fakes import _WRAP_CLIENT

    show = _SimplePlex("show", "Show", key="1")
    show.library_key = "srv:/library/sections/2"
    def own_seasons(_show):
        out = []
        for index in (1, 2):
            season = _SimplePlex("season", f"Season {index}", key=f"1-{index}")
            season.parent_id, season.index = "1", index
            out.append(season)
        return out
    listed, fetches = [], []
    def fill(items):
        fetches.append(sorted(i.item_id for i in items))
        for i in items:
            i.thumb_locked = True
    monkeypatch.setattr(_WRAP_CLIENT, "get_library_seasons", lambda key: listed.append(key) or [])
    monkeypatch.setattr(_WRAP_CLIENT, "get_seasons", own_seasons)
    monkeypatch.setattr(_WRAP_CLIENT, "fill_thumb_locks", fill)
    service = AssetUploadService(test_db)
    service._single_target = True

    seasons = service._seasons_for_show(show)
    assert [s.index for s in seasons] == [1, 2] and listed == []
    assert service._plex_poster_lost(seasons[0]) is False
    assert fetches == [["1-1", "1-2"]]
    # A later pass of the job lists the seasons again; their locks follow the fresh list.
    service._season_list_cache.clear()
    assert service._plex_poster_lost(service._seasons_for_show(show)[1]) is False
    assert fetches == [["1-1", "1-2"], ["1-1", "1-2"]] and listed == []


def test_a_changed_badge_is_reported_once_per_job(test_db, monkeypatch):
    """A job asks about a poster's badge at each of its checks; the reason is logged the first time."""
    class _Hook:
        def badge_stale(self, *_args, **_kwargs):
            return True

    service = AssetUploadService(test_db)
    service._overlay_hook = _Hook()
    show = _SimplePlex("show", "The Institute", key="5")
    said = []
    monkeypatch.setattr("services.asset_upload.log_debug", lambda _tag, message, **_context: said.append(message))

    assert service._badge_stale(show, "/assets/The Institute (2025)/poster.jpg")
    assert service._badge_stale(show, "/assets/The Institute (2025)/poster.jpg")
    assert said == ["Overlay badge changed for The Institute: re-uploading"]


def test_cached_jellyfin_poster_follows_the_image_tag(test_db, tmp_path, monkeypatch):
    """Jellyfin's image tag is the image itself: fetched right after our upload, and a listing
    that shows a different tag, or none, means the poster is no longer ours."""
    from models.server_poster import ServerPoster

    poster = tmp_path / "Jelly (2021)" / "poster.jpg"
    poster.parent.mkdir()
    poster.write_bytes(b"jelly-poster")
    jf = _FakeJellyfin()
    item = _tagged("200", jf.tag)
    item.client = jf
    service, index = _cached_movie_service(test_db, monkeypatch, item)
    asset = {"media_key": "jelly", "path": str(poster), "asset_type": "main", "display_name": "Jelly", "folder_year": 2021}

    assert service()._upload_asset(asset, index, dry_run=False)[0] == 1 and jf.uploads == 1
    assert test_db.query(ServerPoster).filter_by(instance="JF", item_id="200").one().hint == "jf:t2"
    item.native = {"ImageTags": {"Primary": jf.tag}}  # the next listing shows the tag our upload got
    assert service()._upload_asset(asset, index, dry_run=False)[0] == 0 and jf.uploads == 1
    item.native = {"ImageTags": {"Primary": "provider-image"}}  # replaced on the server
    assert service()._upload_asset(asset, index, dry_run=False)[0] == 1 and jf.uploads == 2
    assert test_db.query(ServerPoster).one().hint == "jf:t3"
    item.native = {"ImageTags": {}}  # and then removed altogether
    assert service()._upload_asset(asset, index, dry_run=False)[0] == 1 and jf.uploads == 3


class _FakeTofa(_FakeJellyfin):
    """A Tofa-flavoured client: an upload gets a new image path, which the listing shows as its tag."""
    server_type = "tofa"
    instance_name = "TF"
    server_id = "tofa-1"

    def get_item(self, item_id):
        return _pathed(item_id, self.tag)


def _pathed(item_id, name):
    item = _SimplePlex("movie", "Fox", key=item_id)
    item.native = {"poster_path": f"images/posters/{name}.jpg" if name else None}
    item.image_tag = f"tofa:images/posters/{name}.jpg" if name else ""
    return item


def test_cached_tofa_poster_follows_the_image_path(test_db, tmp_path, monkeypatch):
    """Tofa's listing carries the image's path, new with every upload: recorded right after
    ours, and a listing that shows another path, or none, means the poster is no longer ours."""
    from models.server_poster import ServerPoster

    poster = tmp_path / "Fox (2021)" / "poster.jpg"
    poster.parent.mkdir()
    poster.write_bytes(b"fox-poster")
    tofa = _FakeTofa()
    item = _pathed("300", tofa.tag)
    item.client = tofa
    service, index = _cached_movie_service(test_db, monkeypatch, item)
    asset = {"media_key": "fox", "path": str(poster), "asset_type": "main", "display_name": "Fox", "folder_year": 2021}

    assert service()._upload_asset(asset, index, dry_run=False)[0] == 1 and tofa.uploads == 1
    assert test_db.query(ServerPoster).filter_by(instance="TF", item_id="300").one().hint == "tofa:images/posters/t2.jpg"
    item.image_tag = "tofa:images/posters/t2.jpg"  # the next listing shows the path our upload got
    assert service()._upload_asset(asset, index, dry_run=False)[0] == 0 and tofa.uploads == 1
    item.image_tag = "tofa:images/posters/provider.jpg"  # replaced on the server
    assert service()._upload_asset(asset, index, dry_run=False)[0] == 1 and tofa.uploads == 2
    assert test_db.query(ServerPoster).one().hint == "tofa:images/posters/t3.jpg"
    item.image_tag = ""  # and then no image at all
    assert service()._upload_asset(asset, index, dry_run=False)[0] == 1 and tofa.uploads == 3


def test_a_job_that_sees_only_some_libraries_does_not_call_another_librarys_edition_gone(test_db, tmp_path, monkeypatch):
    """The IMAX cut sits in Movies, the plain cut in Movies 4K, one poster file for both. A webhook
    for the 4K instance sees only the 4K library: IMAX is not gone, it is out of view, so the
    record stays and nothing is sent again."""
    poster = tmp_path / "Knight (2012)" / "poster.jpg"
    poster.parent.mkdir()
    poster.write_bytes(b"knight-poster")
    imax = _SimplePlex("movie", "Knight", key="501")
    imax.edition_title, imax.library_key, imax.library_name = "IMAX", "/library/sections/1", "Movies"
    plain = _SimplePlex("movie", "Knight", key="502")
    plain.library_key, plain.library_name = "/library/sections/2", "Movies 4K"
    in_view = [imax, plain]
    marker = object()
    index = {"movies": marker, "shows": {}, "collections": {}}
    asset = {"media_key": "knight", "path": str(poster), "asset_type": "main", "display_name": "Knight", "folder_year": 2012}

    def run():
        svc = AssetUploadService(test_db)
        monkeypatch.setattr(svc, "_resolve_target_media_type", lambda *a, **k: ("movie", "id-match"))
        monkeypatch.setattr(svc, "_asset_has_arr_availability", lambda *a, **k: (True, None))
        monkeypatch.setattr(svc, "_resolve_index_candidates", lambda sub, *a, **k: list(in_view) if sub is marker else [])
        monkeypatch.setattr(svc, "_plex_poster_lost", lambda _item: False)
        return svc._upload_asset(asset, index, dry_run=False)[0]

    assert run() == 2
    in_view[:] = [plain]  # the 4K instance's webhook
    assert run() == 0
    in_view[:] = [imax, plain]  # the next full run still finds both done
    assert run() == 0

    # With every library on the record in view, an edition that is nowhere to be found is gone
    imax.edition_title = None
    assert run() == 2


class _FakeJellyfinWithArtwork(_FakeJellyfin):
    """Only a poster upload changes the Primary tag; every upload is noted by kind."""

    def __init__(self):
        super().__init__()
        self.sent = []

    def upload_image(self, item, kind, path):
        self.sent.append(kind)
        if kind == "poster":
            self.tag = f"t{self.sent.count('poster') + 1}"
        return True


def test_artwork_follows_a_jellyfin_item_that_came_back_with_its_own_images(test_db, tmp_path, monkeypatch):
    """Jellyfin brings a removed movie back under the same id, so the id says nothing changed.
    The poster check does: when the server's poster is no longer ours, the artwork goes up again."""
    folder = tmp_path / "Jelly (2021)"
    folder.mkdir()
    (folder / "poster.jpg").write_bytes(b"jelly-poster")
    (folder / "background.jpg").write_bytes(b"jelly-background")
    jf = _FakeJellyfinWithArtwork()
    item = _tagged("200", jf.tag)
    item.client = jf
    service, index = _cached_movie_service(test_db, monkeypatch, item)
    poster = {"media_key": "jelly", "path": str(folder / "poster.jpg"), "asset_type": "main", "display_name": "Jelly", "folder_year": 2021}
    background = {**poster, "path": str(folder / "background.jpg"), "artwork_type": "background"}

    def run():
        svc = service()
        return svc._upload_asset(poster, index, dry_run=False)[0], svc._upload_artwork_asset(background, index, dry_run=False).uploaded

    assert run() == (1, 1) and jf.sent == ["poster", "background"]
    item.native = {"ImageTags": {"Primary": jf.tag}}  # the next listing shows our poster
    assert run() == (0, 0)
    item.native = {"ImageTags": {"Primary": "provider-image"}}  # same id, Jellyfin's own images
    assert run() == (1, 1) and jf.sent == ["poster", "background", "poster", "background"]
    item.native = {"ImageTags": {"Primary": jf.tag}}
    assert run() == (0, 0)


def test_a_badged_poster_the_overlay_engine_found_replaced_counts_too(test_db):
    from types import SimpleNamespace

    svc = AssetUploadService(test_db)
    item = _tagged("200", "t1")
    item.client = _FakeJellyfin()
    assert not svc._server_lost(item)
    svc._overlay_hook = SimpleNamespace(lost_on_server={"JF|200"})
    assert svc._server_lost(item)


def test_artwork_stays_put_when_a_plex_poster_was_replaced(test_db, tmp_path, monkeypatch):
    """Plex gives a re-added title a new id, which the artwork rule already sees. A poster someone
    swapped on Plex says nothing about the artwork."""
    folder = tmp_path / "Plexy (2021)"
    folder.mkdir()
    (folder / "poster.jpg").write_bytes(b"plexy-poster")
    (folder / "background.jpg").write_bytes(b"plexy-background")
    item = _SimplePlex("movie", "Plexy", key="300")
    service, index = _cached_movie_service(test_db, monkeypatch, item)
    poster = {"media_key": "plexy", "path": str(folder / "poster.jpg"), "asset_type": "main", "display_name": "Plexy", "folder_year": 2021}
    background = {**poster, "path": str(folder / "background.jpg"), "artwork_type": "background"}

    svc = service()
    assert svc._upload_asset(poster, index, dry_run=False)[0] == 1
    assert svc._upload_artwork_asset(background, index, dry_run=False).uploaded == 1

    again = service()
    monkeypatch.setattr(again, "_plex_poster_lost", lambda _item: True)
    assert again._upload_asset(poster, index, dry_run=False)[0] == 1
    assert again._upload_artwork_asset(background, index, dry_run=False).uploaded == 0


def test_cleared_poster_is_resent_even_without_a_ledger_row(test_db, tmp_path, monkeypatch):
    """An install upgraded after a Jellyfin re-import already cleared the poster has no row for
    it: no image at all on an item the cache calls uploaded still means send it again."""
    from models.server_poster import ServerPoster

    poster = tmp_path / "Gone (2020)" / "poster.jpg"
    poster.parent.mkdir()
    poster.write_bytes(b"gone-poster")
    jf = _FakeJellyfin()
    item = _tagged("300", jf.tag)
    item.client = jf
    service, index = _cached_movie_service(test_db, monkeypatch, item)
    asset = {"media_key": "gone", "path": str(poster), "asset_type": "main", "display_name": "Gone", "folder_year": 2020}

    assert service()._upload_asset(asset, index, dry_run=False)[0] == 1 and jf.uploads == 1
    test_db.query(ServerPoster).delete()
    test_db.commit()
    item.native = {"ImageTags": {}}
    assert service()._upload_asset(asset, index, dry_run=False)[0] == 1 and jf.uploads == 2
    assert test_db.query(ServerPoster).one().hint == "jf:t3"


def test_webhook_cache_gate_resends_when_the_server_lost_the_poster(test_db, tmp_path, monkeypatch):
    """The gate an arr webhook asks ("is this target already uploaded?") says no when the server
    no longer shows our poster, so an upgrade re-import that cleared it gets the poster back."""
    import hashlib

    from asset_upload_fakes import _WRAP_CLIENT

    # Jellyfin: the tag we recorded is gone, or replaced.
    poster = tmp_path / "Gate (2022)" / "poster.jpg"
    poster.parent.mkdir()
    poster.write_bytes(b"gate-poster")
    jf = _FakeJellyfin()
    item = _tagged("400", jf.tag)
    item.client = jf
    service, index = _cached_movie_service(test_db, monkeypatch, item)
    asset = {"media_key": "gate", "path": str(poster), "asset_type": "main", "display_name": "Gate", "folder_year": 2022}
    assert service()._upload_asset(asset, index, dry_run=False)[0] == 1
    gate = lambda: service()._is_asset_fully_cached_for_targets(asset, index=index, media_type_filter="movie", arr_availability=None)  # noqa: E731
    item.native = {"ImageTags": {"Primary": jf.tag}}
    assert gate() is True
    item.native = {"ImageTags": {}}
    assert gate() is False
    item.native = {"ImageTags": {"Primary": "tmdb-image"}}
    assert gate() is False

    # Plex: the selected poster is no longer our upload.
    plex_poster = tmp_path / "Gate Plex (2022)" / "poster.jpg"
    plex_poster.parent.mkdir()
    plex_poster.write_bytes(b"gate-plex-poster")
    monkeypatch.setattr(_WRAP_CLIENT, "instance_name", "Plex")
    plex_item = _SimplePlex("movie", "Gate Plex", key="401")
    plex_item.thumb_path = "/library/metadata/401/thumb/1"
    selected = {"key": f"upload://posters/{hashlib.sha1(b'gate-plex-poster').hexdigest()}"}
    monkeypatch.setattr(_WRAP_CLIENT, "selected_poster_key", lambda it: selected["key"])
    plex_service, plex_index = _cached_movie_service(test_db, monkeypatch, plex_item)
    plex_asset = {"media_key": "gate plex", "path": str(plex_poster), "asset_type": "main", "display_name": "Gate Plex", "folder_year": 2022}
    assert plex_service()._upload_asset(plex_asset, plex_index, dry_run=False)[0] == 1
    plex_gate = lambda: plex_service()._is_asset_fully_cached_for_targets(plex_asset, index=plex_index, media_type_filter="movie", arr_availability=None)  # noqa: E731
    assert plex_gate() is True  # the row from the upload, the thumb hint is new, the selection is ours
    plex_item.thumb_path = "/library/metadata/401/thumb/2"
    selected["key"] = "metadata://posters/tmdb"
    assert plex_gate() is False
    plex_item.thumb_path = ""  # no thumb reported: Plex is asked, and the selection is still not ours
    assert plex_gate() is False


def test_upload_sha_reads_asset_upload_keys_for_movies_and_seasons():
    """Plex names a season upload 'upload://posters/seasons/<n>/<sha1>'; only the sha1 counts."""
    from services.server_posters import upload_sha

    assert upload_sha("plex:upload://posters/fcad6daa62800007c17d8cbe3f268b9e5c085e06") == "fcad6daa62800007c17d8cbe3f268b9e5c085e06"
    assert upload_sha("plex:upload://posters/seasons/0/e5b62e4b7fa822efdedd31302c041463d1a03acb") == "e5b62e4b7fa822efdedd31302c041463d1a03acb"
    assert upload_sha("plex:metadata://posters/tv.plex.agents.movie_b0cc") == ""
    assert upload_sha("") == ""


def test_any_upload_on_plex_stands_only_a_provider_image_is_a_loss(test_db, tmp_path, monkeypatch):
    """Kometa's overlay composite, its asset or mass-poster uploads, a user's own upload: all are
    uploads and all stand, label or not, so Posterflow never ping-pongs with another uploader.
    A provider image or no poster is a reset and goes up again."""
    from asset_upload_fakes import _WRAP_CLIENT

    poster = tmp_path / "Overlaid (2024)" / "poster.jpg"
    poster.parent.mkdir()
    poster.write_bytes(b"overlaid-poster")
    monkeypatch.setattr(_WRAP_CLIENT, "instance_name", "Plex")
    item = _SimplePlex("movie", "Overlaid", key="600")
    item.thumb_path = "/library/metadata/600/thumb/1"
    selected = {"key": "upload://posters/kometa-composite"}
    monkeypatch.setattr(_WRAP_CLIENT, "selected_poster_key", lambda it: selected["key"])
    service, index = _cached_movie_service(test_db, monkeypatch, item)
    asset = {"media_key": "overlaid", "path": str(poster), "asset_type": "main", "display_name": "Overlaid", "folder_year": 2024}

    assert service()._upload_asset(asset, index, dry_run=False)[0] == 1
    item.tags = ["Overlay"]
    item.thumb_path = "/library/metadata/600/thumb/2"
    assert service()._upload_asset(asset, index, dry_run=False)[0] == 0  # Kometa's composite over ours
    assert service()._is_asset_fully_cached_for_targets(asset, index=index, media_type_filter="movie", arr_availability=None) is True
    item.tags = []
    selected["key"] = "upload://posters/kometa-mass-poster-update"
    item.thumb_path = "/library/metadata/600/thumb/3"
    assert service()._upload_asset(asset, index, dry_run=False)[0] == 0  # another tool's upload, no label: still stands
    selected["key"] = "metadata://posters/tmdb"
    item.thumb_path = "/library/metadata/600/thumb/4"
    assert service()._upload_asset(asset, index, dry_run=False)[0] == 1  # reset to the agent's poster: up again
    assert service()._is_asset_fully_cached_for_targets(asset, index=index, media_type_filter="movie", arr_availability=None) is False
    # First sight without a row follows the same rule.
    from models.server_poster import ServerPoster
    test_db.query(ServerPoster).delete()
    test_db.commit()
    selected["key"] = "upload://posters/kometa-composite-2"
    assert service()._upload_asset(asset, index, dry_run=False)[0] == 0
    test_db.query(ServerPoster).delete()
    test_db.commit()
    selected["key"] = ""
    item.thumb_path = ""
    assert service()._upload_asset(asset, index, dry_run=False)[0] == 0  # Plex could not say: left alone
    from util.media_server.plex import NO_IMAGE_SELECTED

    selected["key"] = NO_IMAGE_SELECTED
    assert service()._upload_asset(asset, index, dry_run=False)[0] == 1  # Plex shows no poster at all: up again


def test_plex_locks_are_fetched_in_one_batch_per_library(test_db, tmp_path, monkeypatch):
    """Items the index registered get their poster lock from one batched fetch per library the
    first time one of them is checked; locked items never cost a posters lookup."""
    from asset_upload_fakes import _WRAP_CLIENT

    poster = tmp_path / "Locked (2020)" / "poster.jpg"
    poster.parent.mkdir()
    poster.write_bytes(b"locked-poster")
    monkeypatch.setattr(_WRAP_CLIENT, "instance_name", "Plex")
    item = _SimplePlex("movie", "Locked", key="700")
    item.thumb_path = "/library/metadata/700/thumb/1"
    other = _SimplePlex("movie", "Other", key="701")
    fetches = []
    def fill(items):
        fetches.append(sorted(i.item_id for i in items))
        for i in items:
            i.thumb_locked = True
    monkeypatch.setattr(_WRAP_CLIENT, "fill_thumb_locks", fill)
    lookups = []
    monkeypatch.setattr(_WRAP_CLIENT, "selected_poster_key", lambda it: lookups.append(it.item_id) or "metadata://posters/tmdb")
    service, index = _cached_movie_service(test_db, monkeypatch, item)
    asset = {"media_key": "locked", "path": str(poster), "asset_type": "main", "display_name": "Locked", "folder_year": 2020}

    assert service()._upload_asset(asset, index, dry_run=False)[0] == 1
    svc = service()
    svc._register_for_locks(_WRAP_CLIENT, "/library/sections/1", "movie", [item, other])
    assert svc._upload_asset(asset, index, dry_run=False)[0] == 0
    assert fetches == [["700", "701"]] and lookups == []  # one batch for the library, no per-item lookup
    assert svc._upload_asset(asset, index, dry_run=False)[0] == 0 and fetches == [["700", "701"]]  # fetched once per run
    assert other.thumb_locked is True


class _JellyfinLikeClient:
    """Just enough client for an item that comes from a server without editions."""

    server_type = "jellyfin"
    instance_name = "J"
    server_id = "jf1"
    capabilities = frozenset()

    def supports(self, capability):
        return capability in self.capabilities


def test_upload_asset_tallies_each_server_on_its_own(test_db, monkeypatch):
    """One poster matched on Plex and on Jellyfin: the run's stats say what each server got."""
    from asset_upload_fakes import _WRAP_CLIENT
    from util.media_server.types import MediaServerItem

    service = AssetUploadService(test_db)
    monkeypatch.setattr(_WRAP_CLIENT, "instance_name", "Plex")
    plex = _SimplePlex("movie", "Aliens", key="100")
    jellyfin = MediaServerItem(
        item_id="j1", item_type="movie", title="Aliens", year=1986,
        library_key="jf1:lib1", library_name="Movies",
        paths=["/movies/Aliens (1986)/Aliens.mkv"], client=_JellyfinLikeClient(),
    )
    movies_marker = object()
    index = {"movies": movies_marker, "shows": {}, "collections": {}}
    monkeypatch.setattr(service, "_resolve_target_media_type", lambda *a, **k: ("movie", "id-match"))
    monkeypatch.setattr(service, "_asset_has_arr_availability", lambda *a, **k: (True, None))
    monkeypatch.setattr(service, "_resolve_index_candidates", lambda sub, *a, **k: [plex, jellyfin] if sub is movies_marker else [])
    asset = {"media_key": "aliens", "path": "/x/aliens.jpg", "asset_type": "main", "display_name": "Aliens", "folder_year": 1986}

    stats = service._build_run_stats([asset], {})
    uploaded, matched, *_ = service._upload_asset(asset, index, dry_run=True)
    assert matched is True and uploaded == 2
    assert stats["by_instance"] == {
        "Plex": {"type": "plex", "posters_uploaded": 1, "posters_current": 0, "artwork_uploaded": 0, "artwork_current": 0},
        "J": {"type": "jellyfin", "posters_uploaded": 1, "posters_current": 0, "artwork_uploaded": 0, "artwork_current": 0},
    }
    assert service._build_run_stats([asset], {})["by_instance"] == {}  # a new run starts its tally over


def test_upload_asset_does_not_hold_a_jellyfin_item_for_an_edition(test_db, monkeypatch):
    """Jellyfin has one item per file and no edition field, so an edition upgrade must not
    defer its poster. Only the Plex item that lacks the new edition keeps the webhook waiting."""
    from util.media_server.types import MediaServerItem

    service = AssetUploadService(test_db)

    old = _SimplePlex("movie", "Aliens", key="100")
    old.editionTitle = "Theatrical"
    jellyfin = MediaServerItem(
        item_id="j1", item_type="movie", title="Aliens", year=1986,
        library_key="jf1:lib1", library_name="Movies",
        paths=["/movies/Aliens (1986)/Aliens.mkv"], client=_JellyfinLikeClient(),
    )

    movies_marker = object()
    index = {"movies": movies_marker, "shows": {}, "collections": {}}
    current_items: list = []

    monkeypatch.setattr(service, "_resolve_target_media_type", lambda *a, **k: ("movie", "id-match"))
    monkeypatch.setattr(service, "_asset_has_arr_availability", lambda *a, **k: (True, None))
    monkeypatch.setattr(
        service, "_resolve_index_candidates",
        lambda sub, *a, **k: list(current_items) if sub is movies_marker else [],
    )

    asset = {"media_key": "aliens", "path": "/x/aliens.jpg", "asset_type": "main",
             "display_name": "Aliens", "folder_year": 1986}
    service.set_expected_edition("Extended Cut")

    # Plex still only has the old edition: Jellyfin gets the poster now, Plex is waited on.
    current_items = [old, jellyfin]
    uploaded, matched, *_ = service._upload_asset(asset, index, dry_run=True)
    assert matched is True
    assert uploaded == 1
    assert service.webhook_edition_pending() == "Plex / Movies"

    # Jellyfin alone: nothing to wait for.
    service._begin_upload_run(single_target=True)
    current_items = [jellyfin]
    uploaded, matched, *_ = service._upload_asset(asset, index, dry_run=True)
    assert matched is True
    assert uploaded == 1
    assert service.webhook_edition_pending() == ""


def test_the_edition_wait_is_said_once_a_job_and_says_what_the_server_has(test_db, monkeypatch):
    from util.media_server.types import MediaServerItem

    said = []
    monkeypatch.setattr("services.asset_upload.log_info", lambda tag, message, **kw: said.append(message))
    service = AssetUploadService(test_db)
    old = _SimplePlex("movie", "Aliens", key="100")
    jellyfin = MediaServerItem(item_id="j1", item_type="movie", title="Aliens", year=1986, library_key="jf1:lib1", library_name="Movies",
                               paths=["/movies/Aliens (1986)/Aliens.mkv"], client=_JellyfinLikeClient())
    movies_marker = object()
    index = {"movies": movies_marker, "shows": {}, "collections": {}}
    current_items = [old, jellyfin]
    monkeypatch.setattr(service, "_resolve_target_media_type", lambda *a, **k: ("movie", "id-match"))
    monkeypatch.setattr(service, "_asset_has_arr_availability", lambda *a, **k: (True, None))
    monkeypatch.setattr(service, "_resolve_index_candidates", lambda sub, *a, **k: list(current_items) if sub is movies_marker else [])
    asset = {"media_key": "aliens", "path": "/x/aliens.jpg", "asset_type": "main", "display_name": "Aliens", "folder_year": 1986}
    service.set_expected_edition("Extended Cut")

    def waits():
        return [message for message in said if "has not scanned" in message]

    for _file in range(3):  # the title's poster and its artwork
        service._upload_asset(asset, index, dry_run=True)
    service._begin_upload_run(single_target=True)  # the job's next look
    service._upload_asset(asset, index, dry_run=True)
    assert len(waits()) == 1 and service.webhook_edition_pending() == "Plex / Movies"
    assert waits()[0].startswith("Plex / Movies has not scanned the 'Extended Cut' edition of ")
    assert waits()[0].endswith(" in yet (it has the copy with no edition); sending to the other servers and waiting for it")

    service._begin_upload_run(single_target=False)  # another job says it again
    current_items = [old]
    service.set_expected_edition(AssetUploadService.DEFAULT_EDITION_MOVIE)
    old.editionTitle = "Theatrical"
    service._upload_asset(asset, index, dry_run=True)
    assert len(waits()) == 2 and " has not scanned the copy with no edition of " in waits()[1]
    assert waits()[1].endswith(" in yet (it has the 'Theatrical' edition); waiting for it")


def test_upload_lines_name_the_edition_of_each_copy(test_db, monkeypatch):
    """Two editions of a movie kept in one library both get the poster: the lines tell them apart."""
    said = []
    monkeypatch.setattr("services.asset_upload.log_info", lambda tag, message, **kw: said.append(message))
    service = AssetUploadService(test_db)
    plain = _SimplePlex("movie", "Aliens", key="100")
    extended = _SimplePlex("movie", "Aliens", key="200")
    extended.editionTitle = "Extended Cut"
    movies_marker = object()
    index = {"movies": movies_marker, "shows": {}, "collections": {}}
    monkeypatch.setattr(service, "_resolve_target_media_type", lambda *a, **k: ("movie", "id-match"))
    monkeypatch.setattr(service, "_asset_has_arr_availability", lambda *a, **k: (True, None))
    monkeypatch.setattr(service, "_resolve_index_candidates", lambda sub, *a, **k: [plain, extended] if sub is movies_marker else [])
    asset = {"media_key": "aliens", "path": "/x/aliens.jpg", "asset_type": "main", "display_name": "Aliens", "folder_year": 1999}

    outcome = service._upload_asset(asset, index, dry_run=True)
    assert outcome.uploaded == 2
    sent = [message for message in said if "Uploaded Poster for" in message]
    assert len(sent) == 2 and sent[0].endswith("Aliens (1999) → Plex / Movies") and sent[1].endswith("Aliens (1999) [Extended Cut] → Plex / Movies")


def test_clear_upload_cache_for_target_covers_artwork(test_db, tmp_path):
    """An edition change (or a Reapply) must forget the artwork too, or Plex's new edition item
    gets the poster and none of the logo/background."""
    folder = tmp_path / "Aliens (1986)"
    folder.mkdir()
    poster = folder / "poster.jpg"
    poster.write_bytes(b"p")
    logo = folder / "logo.png"
    logo.write_bytes(b"l")

    from models.setting import upsert_setting as _upsert_setting
    _upsert_setting(test_db, "poster_destination", str(tmp_path))
    test_db.commit()

    for path in (poster, logo):
        test_db.add(AssetUploadRecord(
            file_path=str(path),
            uploaded_to_libraries=json.dumps(["Movies"]),
            uploaded_to_library_keys=json.dumps(["abc123"]),
            uploaded_editions=json.dumps(["Theatrical"]),
            uploaded_media_types=json.dumps(["movies"]),
            file_hash=None,
        ))
    test_db.commit()

    service = AssetUploadService(test_db)
    removed = service.clear_upload_cache_for_target(media_type="movie", title="Aliens", year=1986)

    assert removed == 2
    assert test_db.query(AssetUploadRecord).count() == 0


def _season_index(show_key: str, season_key: str) -> dict:
    """One show with one season on a single Plex-like server; ids are what the test says."""
    show = _FakePlexItem("show", "Chicago Fire", 2012, "TV Shows", section_id=1, server_id="plex-a", rating_key=show_key)
    season = _FakePlexItem("season", "Season 1", None, "TV Shows", section_id=1, server_id="plex-a", rating_key=season_key)
    season.index = 1
    season.parentRatingKey = show_key
    season.parentTitle = "Chicago Fire"
    show.seasons = lambda: [season]
    return {"movies": {}, "shows": {"chicagofire": [show]}, "collections": {}}


def _seed_season_record(test_db, file_path, *, rating_keys):
    test_db.add(AssetUploadRecord(
        file_path=str(file_path),
        file_hash=None,
        uploaded_to_libraries=json.dumps(["TV Shows"]),
        uploaded_to_library_keys=json.dumps(["plex-a:1"]),
        uploaded_to_rating_keys=json.dumps(rating_keys),
        uploaded_editions=json.dumps([]),
        uploaded_media_types=json.dumps(["seasons"]),
    ))
    test_db.commit()


def _season_asset(file_path):
    return {"media_key": "chicagofire", "path": str(file_path), "display_name": "Chicago Fire", "asset_type": "season", "season_number": 1, "folder_year": 2012}


def test_readded_season_under_unchanged_show_is_reuploaded_once_its_id_is_known(test_db, tmp_path):
    """Jellyfin keys items by folder path, so a renamed season folder is a new season under the
    same show. Season ids are recorded beside the show's; the first sight is the baseline."""
    file_path = tmp_path / "Chicago Fire (2012)" / "Season01.jpg"
    file_path.parent.mkdir(parents=True, exist_ok=True)
    file_path.write_bytes(b"poster")
    asset = _season_asset(file_path)
    _seed_season_record(test_db, file_path, rating_keys=["rk-SHOW"])  # legacy record: show id only

    record = lambda: json.loads(test_db.query(AssetUploadRecord).filter(AssetUploadRecord.file_path == str(file_path)).one().uploaded_to_rating_keys)  # noqa: E731
    uploaded, matched, *_rest = AssetUploadService(test_db)._upload_asset(asset, _season_index("rk-SHOW", "s-OLD"), dry_run=False, media_type_filter="show")
    assert (uploaded, matched) == (0, True) and record() == ["rk-SHOW", "season:rk-SHOW:s-OLD"]  # baseline: backfilled, not re-sent

    uploaded, matched, *_rest = AssetUploadService(test_db)._upload_asset(asset, _season_index("rk-SHOW", "s-NEW"), dry_run=False, media_type_filter="show")
    assert (uploaded, matched) == (1, True) and "season:rk-SHOW:s-NEW" in record()  # same show, new season id: re-applied

    assert AssetUploadService(test_db)._upload_asset(asset, _season_index("rk-SHOW", "s-NEW"), dry_run=False, media_type_filter="show")[0] == 0


def test_webhook_cache_gate_sees_a_readded_season(test_db, tmp_path):
    file_path = tmp_path / "Chicago Fire (2012)" / "Season01.jpg"
    file_path.parent.mkdir(parents=True, exist_ok=True)
    file_path.write_bytes(b"poster")
    asset = _season_asset(file_path)
    _seed_season_record(test_db, file_path, rating_keys=["rk-SHOW", "season:rk-SHOW:s-OLD"])
    availability = {"movies": {}, "shows": {}}

    service = AssetUploadService(test_db)
    assert service._is_asset_fully_cached_for_targets(asset, index=_season_index("rk-SHOW", "s-NEW"), media_type_filter="show", arr_availability=availability) is False
    assert service._single_target_reason == "season_re_added"
    # A fresh service (one per webhook job) with the known season id: cached.
    assert AssetUploadService(test_db)._is_asset_fully_cached_for_targets(asset, index=_season_index("rk-SHOW", "s-OLD"), media_type_filter="show", arr_availability=availability) is True


def _year_off_show(show_key: str = "rk-SHOW"):
    """Chicago Fire as a server dates it a year before Sonarr does, in a placed folder with no ids
    in its name: only the ids Sonarr holds for the folder reach the show."""
    index = _season_index(show_key, "s-1")
    show = index["shows"]["chicagofire"][0]
    show.year = 2011
    show.provider_ids = {"tvdb": "258541", "imdb": "tt2261391"}
    index["shows"].update({"id:tvdb:258541": [show], "id:imdb:tt2261391": [show]})
    held = {"has_episodes": True, "seasons": {1: True}, "tvdb_id": 258541, "imdb_id": "tt2261391"}
    return index, {"movies": {}, "shows": dict.fromkeys(("chicagofire", "chicagofire::2012"), held)}


def _show_asset(file_path):
    return {**_season_asset(file_path), "asset_type": "main", "season_number": None}


def test_webhook_cache_gate_reaches_a_show_by_its_arrs_ids_like_the_upload(test_db, tmp_path):
    """What the upload sent through Sonarr's ids, the check ahead of a job finds by them too."""
    folder = tmp_path / "Chicago Fire (2012)"
    folder.mkdir()
    for name in ("poster.jpg", "Season01.jpg"):
        (folder / name).write_bytes(b"poster")
    assets = [_show_asset(folder / "poster.jpg"), _season_asset(folder / "Season01.jpg")]
    index, arr = _year_off_show()

    for asset in assets:
        assert AssetUploadService(test_db)._upload_asset(asset, index, dry_run=False, media_type_filter="show", arr_availability=arr).uploaded == 1
    for asset in assets:
        assert AssetUploadService(test_db)._is_asset_fully_cached_for_targets(asset, index=index, media_type_filter="show", arr_availability=arr) is True
    # With no Arr to ask, the folder's name and year are all there is: the show is not found.
    assert AssetUploadService(test_db)._is_asset_fully_cached_for_targets(assets[0], index=index, media_type_filter="show", arr_availability={}) is False


def test_series_show_poster_status_reaches_a_show_by_its_arrs_ids(test_db, tmp_path):
    file_path = tmp_path / "Chicago Fire (2012)" / "poster.jpg"
    file_path.parent.mkdir()
    file_path.write_bytes(b"poster")
    asset = _show_asset(file_path)
    index, arr = _year_off_show()
    assert AssetUploadService(test_db)._upload_asset(asset, index, dry_run=False, media_type_filter="show", arr_availability=arr).uploaded == 1

    assert _series_show_poster_status(AssetUploadService(test_db), asset, index, arr) == "current"
    readded, _arr = _year_off_show("rk-NEW")
    assert _series_show_poster_status(AssetUploadService(test_db), asset, readded, arr) == "re_added"


def test_webhook_cache_gate_needs_no_baseline_for_a_readded_season(test_db, tmp_path):
    """Unlike a full run, a webhook event for a season is itself the evidence it was (re-)added:
    a record that knows the show but not this season's id is not cached, so the job clears the
    season's record and sends the poster again."""
    file_path = tmp_path / "Chicago Fire (2012)" / "Season01.jpg"
    file_path.parent.mkdir(parents=True, exist_ok=True)
    file_path.write_bytes(b"poster")
    asset = _season_asset(file_path)
    _seed_season_record(test_db, file_path, rating_keys=["rk-SHOW"])  # legacy record: show id only
    availability = {"movies": {}, "shows": {}}

    service = AssetUploadService(test_db)
    assert service._is_asset_fully_cached_for_targets(asset, index=_season_index("rk-SHOW", "s-NEW"), media_type_filter="show", arr_availability=availability) is False
    assert service._single_target_reason == "season_re_added"
    # The job then clears that season's record and the upload pass re-sends it.
    service._get_destination_dir = lambda: tmp_path
    service._get_local_assets = lambda *a, **k: [asset]
    assert service.clear_upload_cache_for_target(media_type="show", title="Chicago Fire", year=2012, season_number=1) == 1
    assert AssetUploadService(test_db)._upload_asset(asset, _season_index("rk-SHOW", "s-NEW"), dry_run=False, media_type_filter="show")[0] == 1
    keys = json.loads(test_db.query(AssetUploadRecord).filter(AssetUploadRecord.file_path == str(file_path)).one().uploaded_to_rating_keys)
    assert keys == ["rk-SHOW", "season:rk-SHOW:s-NEW"]


def test_forget_uploads_drops_only_the_reset_libraries_and_kinds(test_db):
    """A reset on some libraries forgets those libraries for the reset kinds only; a record with
    nowhere left goes, and a legacy names-only record goes since it cannot say which server."""
    def record(path, keys, names=("Movies",)):
        test_db.add(AssetUploadRecord(file_path=path, uploaded_to_libraries=json.dumps(list(names)), uploaded_to_library_keys=json.dumps(keys),
                                     uploaded_to_rating_keys="[]", uploaded_editions="[]", uploaded_media_types=json.dumps(["movies"])))
    record("/a/Heat (1995)/poster.jpg", ["plex-a:1", "jf-1:9"])
    record("/a/Heat (1995)/logo.png", ["plex-a:1"])
    record("/a/Heat (1995)/background.jpg", ["plex-a:1", "jf-1:9"])
    record("/a/Old (1990)/poster.jpg", [])  # legacy: names only
    record("/a/Other (2000)/poster.jpg", ["plex-b:1"])
    test_db.commit()
    keys = lambda path: (lambda r: json.loads(r.uploaded_to_library_keys) if r else None)(test_db.query(AssetUploadRecord).filter_by(file_path=path).first())  # noqa: E731

    assert AssetUploadService(test_db).forget_uploads({"plex-a:1"}, ["poster", "background"]) == 3
    assert keys("/a/Heat (1995)/poster.jpg") == ["jf-1:9"] and keys("/a/Heat (1995)/background.jpg") == ["jf-1:9"]
    assert keys("/a/Heat (1995)/logo.png") == ["plex-a:1"]  # logos were not reset
    assert keys("/a/Old (1990)/poster.jpg") is None and keys("/a/Other (2000)/poster.jpg") == ["plex-b:1"]
    assert AssetUploadService(test_db).forget_uploads({"plex-a:1"}, ["logo"]) == 1 and keys("/a/Heat (1995)/logo.png") is None
    assert AssetUploadService(test_db).forget_uploads(set(), ["poster"]) == 0


def test_cached_poster_is_reuploaded_when_its_overlay_badge_changes(test_db, tmp_path, monkeypatch):
    """Badges ride on Asset Upload: a poster the cache would skip still goes up again when its
    badge changed (overlays switched on, a badge that no longer applies), badged or plain."""
    from PIL import Image

    from models.overlay import OverlayItem
    from models.setting import upsert_setting
    from services.overlays.config import save_config
    from asset_upload_fakes import _WRAP_CLIENT, uploads

    poster = tmp_path / "The Matrix (1999)" / "poster.jpg"
    poster.parent.mkdir()
    Image.new("RGB", (1000, 1500), (90, 90, 90)).save(poster, format="JPEG", quality=95)
    upsert_setting(test_db, "plex_instances", json.dumps([{"name": "Plex", "url": "http://fake-wrap", "api_key": "token", "type": "plex"}]))
    upsert_setting(test_db, "plex_library_config", json.dumps([{"instance_name": "Plex", "libraries": [{"key": "1", "title": "Movies", "type": "movie", "enabled": True}]}]))
    test_db.commit()
    monkeypatch.setattr(_WRAP_CLIENT, "instance_name", "Plex")

    item = _SimplePlex("movie", "The Matrix", key="100")
    item.ratings = {"audience": 8.4}
    movies_marker = object()
    index = {"movies": movies_marker, "shows": {}, "collections": {}}

    def service():
        svc = AssetUploadService(test_db)  # a new run builds its own overlay engine
        monkeypatch.setattr(svc, "_resolve_target_media_type", lambda *a, **k: ("movie", "id-match"))
        monkeypatch.setattr(svc, "_asset_has_arr_availability", lambda *a, **k: (True, None))
        monkeypatch.setattr(svc, "_resolve_index_candidates", lambda sub, *a, **k: [item] if sub is movies_marker else [])
        return svc

    asset = {"media_key": "matrix", "path": str(poster), "asset_type": "main", "display_name": "The Matrix", "folder_year": 1999}
    before = len(uploads("100"))
    # Overlays off: a plain upload, then a cached skip.
    assert service()._upload_asset(asset, index, dry_run=False)[0] == 1
    assert service()._upload_asset(asset, index, dry_run=False)[0] == 0
    assert len(uploads("100")) == before + 1 and uploads("100")[-1][2] == poster.read_bytes()
    # Overlays on with a rating badge: the cached poster's badge is stale → up again, badged.
    save_config(test_db, {"enabled": True, "types": {"rating": {"enabled": True}}})
    assert service()._upload_asset(asset, index, dry_run=False)[0] == 1
    assert uploads("100")[-1][2] != poster.read_bytes()
    row = test_db.query(OverlayItem).filter_by(instance="Plex", item_id="100").one()
    assert row.sig.startswith("rating:") and row.source_path == str(poster)
    # Current now: skipped again.
    assert service()._upload_asset(asset, index, dry_run=False)[0] == 0
    # Overlays off again: the badge must come off → the plain file goes up and the record is dropped.
    save_config(test_db, {"enabled": False, "types": {"rating": {"enabled": True}}})
    assert service()._upload_asset(asset, index, dry_run=False)[0] == 1
    assert uploads("100")[-1][2] == poster.read_bytes() and test_db.query(OverlayItem).count() == 0


def _keys(test_db, file_path):
    return json.loads(test_db.query(AssetUploadRecord).filter(AssetUploadRecord.file_path == str(file_path)).one().uploaded_to_rating_keys)


def _rematch_movie(tmp_path, monkeypatch):
    """A placed movie poster, its asset, an index with the one movie (id rk-1) and that movie."""
    from asset_upload_fakes import _WRAP_CLIENT
    monkeypatch.setattr(_WRAP_CLIENT, "server_id", "plex-a")
    file_path = tmp_path / "Dual Lib Movie (2026)" / "poster.jpg"
    file_path.parent.mkdir(parents=True, exist_ok=True)
    file_path.write_bytes(b"poster")
    asset = {"media_key": "duallibmovie", "path": str(file_path), "display_name": "Dual Lib Movie", "asset_type": "main", "season_number": None, "folder_year": 2026}
    index = _readded_movie_index("rk-1")
    return file_path, asset, index, index["movies"]["duallibmovie"][0]


def test_a_rematched_movie_keeps_its_id_and_gets_its_poster_again(test_db, tmp_path, monkeypatch):
    """Plex re-matching a title keeps its rating key and the poster field's lock but gives it a
    new guid, and the bundle folder is named after the guid: the uploads stay in the old one.
    The guid is recorded beside the id; the first sight is the baseline."""
    file_path, asset, index, movie = _rematch_movie(tmp_path, monkeypatch)
    _seed_movie_record(test_db, file_path, rating_keys=["rk-1"])  # uploaded before guids were recorded

    def run(dry_run=False):
        return AssetUploadService(test_db)._upload_asset(asset, index, dry_run=dry_run, media_type_filter="movie")[0]

    movie.guid = "plex://movie/old"
    movie.thumb_locked = True  # as after a real re-match: the lock alone says "a chosen poster, leave it"
    hashed = []
    with monkeypatch.context() as patch:
        patch.setattr(AssetUploadService, "_compute_file_hash", lambda self, path: hashed.append(path))
        assert run() == 0 and _keys(test_db, file_path) == ["bundle:plex-a:rk-1:plex://movie/old", "rk-1"]  # baseline: noted, not re-sent
    assert hashed == []  # the note is a write of the key list, the file is not read again
    assert run() == 0

    movie.guid = "plex://movie/new"
    assert run(dry_run=True) == 1 and _keys(test_db, file_path) == ["bundle:plex-a:rk-1:plex://movie/old", "rk-1"]  # a dry run reports, records nothing
    assert run() == 1 and _keys(test_db, file_path) == ["bundle:plex-a:rk-1:plex://movie/new", "rk-1"]
    assert run() == 0

    movie.guid = "plex://movie/old"  # matched back: the guid it had before is not kept
    assert run() == 1 and run() == 0


def test_webhook_cache_gate_sees_a_rematched_movie(test_db, tmp_path, monkeypatch):
    file_path, asset, index, movie = _rematch_movie(tmp_path, monkeypatch)
    _seed_movie_record(test_db, file_path, rating_keys=["bundle:plex-a:rk-1:plex://movie/old", "rk-1"])

    def cached():
        return AssetUploadService(test_db)._is_asset_fully_cached_for_targets(
            asset, index=index, media_type_filter="movie", arr_availability={"movies": {}, "shows": {}})

    movie.guid = "plex://movie/old"
    assert cached() is True
    movie.guid = "plex://movie/new"
    assert cached() is False
    movie.guid = None  # Plex gave no guid: nothing to compare, nothing re-sent
    assert cached() is True


def test_a_rematched_show_gets_its_season_posters_again(test_db, tmp_path, monkeypatch):
    """A season's uploads sit in its show's bundle, so its record keeps the show's guid."""
    from asset_upload_fakes import _WRAP_CLIENT
    monkeypatch.setattr(_WRAP_CLIENT, "server_id", "plex-a")
    file_path = tmp_path / "Chicago Fire (2012)" / "Season01.jpg"
    file_path.parent.mkdir(parents=True, exist_ok=True)
    file_path.write_bytes(b"poster")
    asset = _season_asset(file_path)
    _seed_season_record(test_db, file_path, rating_keys=["rk-SHOW", "season:rk-SHOW:s-1"])
    index = _season_index("rk-SHOW", "s-1")
    show = index["shows"]["chicagofire"][0]

    def run():
        return AssetUploadService(test_db)._upload_asset(asset, index, dry_run=False, media_type_filter="show")[0]

    def cached():
        return AssetUploadService(test_db)._is_asset_fully_cached_for_targets(
            asset, index=index, media_type_filter="show", arr_availability={"movies": {}, "shows": {}})

    show.guid = "plex://show/old"
    assert run() == 0 and _keys(test_db, file_path) == ["bundle:plex-a:rk-SHOW:plex://show/old", "rk-SHOW", "season:rk-SHOW:s-1"]
    assert cached() is True

    show.guid = "plex://show/new"
    assert cached() is False
    assert run() == 1 and _keys(test_db, file_path) == ["bundle:plex-a:rk-SHOW:plex://show/new", "rk-SHOW", "season:rk-SHOW:s-1"]
    assert run() == 0


def test_a_rematched_title_gets_its_artwork_again(test_db, tmp_path, monkeypatch):
    """Backgrounds, logos and square art sit in the same bundle as the poster, and on Plex the
    guid is the only thing that says they are gone. The job says so once per title."""
    folder = tmp_path / "Plexy (2021)"
    folder.mkdir()
    (folder / "poster.jpg").write_bytes(b"plexy-poster")
    (folder / "background.jpg").write_bytes(b"plexy-background")
    from asset_upload_fakes import _WRAP_CLIENT
    monkeypatch.setattr(_WRAP_CLIENT, "server_id", "plex-a")
    item = _SimplePlex("movie", "Plexy", key="310")
    item.guid = "plex://movie/old"
    service, index = _cached_movie_service(test_db, monkeypatch, item)
    poster = {"media_key": "plexy", "path": str(folder / "poster.jpg"), "asset_type": "main", "display_name": "Plexy", "folder_year": 2021}
    background = {**poster, "path": str(folder / "background.jpg"), "artwork_type": "background"}

    def run(svc):
        return svc._upload_asset(poster, index, dry_run=False)[0], svc._upload_artwork_asset(background, index, dry_run=False).uploaded

    assert run(service()) == (1, 1)  # a fresh upload records the guid with it
    assert _keys(test_db, folder / "background.jpg") == ["310", "bundle:plex-a:310:plex://movie/old"]
    assert run(service()) == (0, 0)
    assert service()._is_artwork_cached_for_targets(background, index=index, arr_availability=None) is True

    item.guid = "plex://movie/new"
    moved = service()
    assert moved._is_artwork_cached_for_targets(background, index=index, arr_availability=None) is False
    assert run(moved) == (1, 1)
    assert _keys(test_db, folder / "background.jpg") == ["310", "bundle:plex-a:310:plex://movie/new"]
    assert sum(key.startswith("rematched|") for key in moved._said_reupload) == 1
    assert run(service()) == (0, 0)


def test_only_a_plex_item_has_a_bundle_tag(monkeypatch):
    """The tag names the server, the item and the guid of its bundle. Jellyfin and Tofa keep no
    bundles: nothing is recorded or compared for their items."""
    from asset_upload_fakes import _WRAP_CLIENT
    monkeypatch.setattr(_WRAP_CLIENT, "server_id", "plex-a")
    item = _SimplePlex("movie", "Plexy", key="45")
    assert AssetUploadService._bundle_tag(item) is None  # Plex gave no guid
    item.guid = "plex://movie/a"
    assert AssetUploadService._bundle_tag(item) == "bundle:plex-a:45:plex://movie/a"
    item.edition_title = "Extended"  # an edition is an item with a bundle of its own
    assert AssetUploadService._bundle_tag(item) == "bundle:plex-a:45:plex://movie/a/edition/Extended"
    item.client = _FakeJellyfin()
    assert AssetUploadService._bundle_tag(item) is None


def test_a_bundle_tag_is_compared_only_with_its_own_item_on_its_own_server():
    """Two Plex servers can give one file's title the same item id: each keeps its own guid."""
    moved = AssetUploadService._bundle_moved
    on_record = {"45", "bundle:plex-a:45:plex://movie/a"}
    assert moved("bundle:plex-a:45:plex://movie/a", on_record) is False
    assert moved("bundle:plex-a:45:plex://movie/b", on_record) is True
    assert moved("bundle:plex-b:45:plex://movie/b", on_record) is False  # another server: its first sight
    assert moved("bundle:plex-a:450:plex://movie/b", on_record) is False  # another item
    assert moved(None, on_record) is False


def test_mark_uploaded_keeps_one_bundle_tag_per_item_and_server(test_db, tmp_path):
    file_path = tmp_path / "The Matrix (1999)" / "poster.jpg"
    file_path.parent.mkdir(parents=True, exist_ok=True)
    file_path.write_bytes(b"poster")
    service = AssetUploadService(test_db)
    for tag in ("bundle:plex-a:45:plex://movie/a", "bundle:plex-b:45:plex://movie/x", "bundle:plex-a:45:plex://movie/b"):
        service._mark_uploaded(str(file_path), library_name="Movies", library_key="plex-a:1", media_type="movies", rating_key="45", bundle_tag=tag)
    assert _keys(test_db, file_path) == ["45", "bundle:plex-a:45:plex://movie/b", "bundle:plex-b:45:plex://movie/x"]
