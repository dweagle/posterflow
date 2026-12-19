"""Webhook/manual background jobs: run_full_upload orchestration, job outcomes,
cache gates, series+season passes, and retry behavior (targeted index + ARR reconnect)."""

import json
from pathlib import Path

from models.setting import Setting
from models.job import Job
from services.asset_upload import AssetUploadService


def test_run_full_upload_dry_run_reapply_does_not_clear_cache(test_db, monkeypatch):
    service = AssetUploadService(test_db)
    calls = {"clear": 0}

    monkeypatch.setattr(service, "_prepare_upload_context", lambda: (None, Path("/tmp"), {}, {}))
    monkeypatch.setattr(service, "_discover_local_assets", lambda _destination: [{"asset_type": "main", "path": "a.jpg"}])
    monkeypatch.setattr(service, "_build_arr_availability_index", lambda *args, **kwargs: {})
    monkeypatch.setattr(service, "_process_assets_for_upload", lambda **_kwargs: None)
    monkeypatch.setattr(service, "_persist_upload_cache", lambda: None)

    def _clear_cache() -> None:
        calls["clear"] += 1

    monkeypatch.setattr(service, "_clear_upload_cache", _clear_cache)

    result = service.run_full_upload(dry_run=True, reapply=True, remove_overlay_label=False)

    assert result["success"] is True
    assert result["dry_run"] is True
    assert calls["clear"] == 0


def test_run_full_upload_live_reapply_clears_cache(test_db, monkeypatch):
    service = AssetUploadService(test_db)
    calls = {"clear": 0}

    monkeypatch.setattr(service, "_prepare_upload_context", lambda: (None, Path("/tmp"), {}, {}))
    monkeypatch.setattr(service, "_discover_local_assets", lambda _destination: [{"asset_type": "main", "path": "a.jpg"}])
    monkeypatch.setattr(service, "_build_arr_availability_index", lambda *args, **kwargs: {})
    monkeypatch.setattr(service, "_process_assets_for_upload", lambda **_kwargs: None)
    monkeypatch.setattr(service, "_persist_upload_cache", lambda: None)

    def _clear_cache() -> None:
        calls["clear"] += 1

    monkeypatch.setattr(service, "_clear_upload_cache", _clear_cache)

    result = service.run_full_upload(dry_run=False, reapply=True, remove_overlay_label=False)

    assert result["success"] is True
    assert result["dry_run"] is False
    assert calls["clear"] == 1


class _RestHook:
    """Enough of the overlay engine for the end of a full run."""

    def __init__(self, badges=True, error=None):
        self.badges, self.error, self.runs, self.off_turn = badges, error, [], None
        self.preloads = 0

    def badges_server_images(self):
        return self.badges

    def preload_records(self):
        pass

    def preload_media(self):
        self.preloads += 1
        if self.error:
            raise self.error

    def run(self, **kwargs):
        self.runs.append({k: v for k, v in kwargs.items() if k != "progress"})
        kwargs["progress"]("processing", 3, 10, "Overlays: Film")
        if self.error:
            raise self.error
        return {}


def _full_run(test_db, monkeypatch, hook, *, dry_run=False, progress_callback=None):
    service = AssetUploadService(test_db)
    order = []
    monkeypatch.setattr(service, "_prepare_upload_context", lambda: (None, Path("/tmp"), {}, {}))
    monkeypatch.setattr(service, "_discover_local_assets", lambda _destination: [{"asset_type": "main", "path": "a.jpg"}])
    monkeypatch.setattr(service, "_build_arr_availability_index", lambda *args, **kwargs: {})
    monkeypatch.setattr(service, "_process_assets_for_upload", lambda **_kwargs: order.append("posters"))
    monkeypatch.setattr(service, "_persist_upload_cache", lambda: None)
    service._overlay_hook = hook
    if hook is not None:
        run, preload = hook.run, hook.preload_media
        hook.run = lambda **kwargs: (order.append("the rest"), run(**kwargs))[1]
        hook.preload_records = lambda: order.append("badge records")
        hook.preload_media = lambda: (order.append("file details"), preload())[1]
    result = service.run_full_upload(dry_run=dry_run, reapply=False, remove_overlay_label=False, progress_callback=progress_callback)
    return result, order


def test_full_run_ends_by_badging_what_it_had_no_file_for(test_db, monkeypatch):
    """Items with no Posterflow poster and episodes with no Posterflow card: with those options
    on, the upload run badges them itself, after the posters it sends."""
    hook = _RestHook()
    heard = []
    result, order = _full_run(test_db, monkeypatch, hook, progress_callback=lambda done, total, stats, message: heard.append((done, total, message)))
    # The pass lists each library's media files, so they are read once, before the posters, for both.
    # The badge records the posters are checked against are read up front too, in one go.
    assert result["success"] is True and order == ["badge records", "file details", "posters", "the rest"] and hook.preloads == 1
    assert hook.runs == [{"mode": "incremental", "dry_run": False, "rest_only": True}]
    assert heard == [(0, 1, "Overlays: reading file details"), (650, 1000, "Overlays: Film")]  # 3 of 10 through the pass, which is the second half of the run

    dry = _RestHook()
    _full_run(test_db, monkeypatch, dry, dry_run=True)
    assert dry.runs == [{"mode": "incremental", "dry_run": True, "rest_only": True}] and dry.preloads == 1


def _run_parts(test_db, monkeypatch, hook):
    """A full run of 3 posters and 1 artwork file, each part reporting its own start and end."""
    service = AssetUploadService(test_db)
    heard = []
    monkeypatch.setattr(service, "_prepare_upload_context", lambda: (None, Path("/tmp"), {}, {}))
    monkeypatch.setattr(service, "_discover_local_assets", lambda _destination: [{"asset_type": "main", "path": f"{n}.jpg"} for n in range(3)])
    monkeypatch.setattr(service, "_local_art", lambda *args, **kwargs: [{"path": "logo.png", "artwork_type": "logo"}])
    monkeypatch.setattr(service, "_build_arr_availability_index", lambda *args, **kwargs: {})
    monkeypatch.setattr(service, "_process_assets_for_upload", lambda **kw: [kw["progress_callback"](n, 3, {}, f"poster {n}/3") for n in (0, 3)])
    monkeypatch.setattr(service, "_process_artwork_for_upload", lambda **kw: [kw["progress_callback"](n, 1, {}, f"artwork {n}/1") for n in (0, 1)])
    monkeypatch.setattr(service, "_persist_upload_cache", lambda: None)
    service._overlay_hook = hook
    result = service.run_full_upload(dry_run=False, reapply=False, remove_overlay_label=False,
                                     progress_callback=lambda done, total, stats, message: heard.append((done, message)))
    assert result["success"] is True
    return heard


def test_each_part_of_a_full_run_gets_its_share_of_the_bar(test_db, monkeypatch):
    """The bar used to fill up during the posters, then sit at the end through the artwork and
    the badging after them. Each part now moves it across its own share of the run."""
    with_badging = _run_parts(test_db, monkeypatch, _RestHook())
    assert with_badging == [(0, "Overlays: reading file details"), (0, "poster 0/3"), (375, "poster 3/3"), (375, "artwork 0/1"), (500, "artwork 1/1"), (650, "Overlays: Film")]

    files_only = _run_parts(test_db, monkeypatch, _RestHook(badges=False))  # nothing to badge after: the files take the whole bar
    assert files_only == [(0, "poster 0/3"), (750, "poster 3/3"), (750, "artwork 0/1"), (1000, "artwork 1/1")]
    assert [done for done, _ in with_badging] == sorted(done for done, _ in with_badging)  # never backward


def test_full_run_skips_the_pass_when_nothing_asks_for_it(test_db, monkeypatch):
    off = _RestHook(badges=False)  # overlays off, or neither "no Posterflow file" option on
    result, order = _full_run(test_db, monkeypatch, off)
    assert result["success"] is True and order == ["badge records", "posters"] and off.runs == [] and off.preloads == 0  # no pass after: each item is asked for its own files
    result, order = _full_run(test_db, monkeypatch, None)  # no engine: overlays off and nothing badged
    assert result["success"] is True and order == ["posters"]


def test_a_failed_pass_never_fails_the_upload(test_db, monkeypatch):
    result, order = _full_run(test_db, monkeypatch, _RestHook(error=RuntimeError("TMDB did not answer")))
    assert result["success"] is True and order == ["badge records", "file details", "posters", "the rest"]  # nor does a failed read up front


def test_an_image_kind_a_server_item_cannot_take_is_skipped_not_failed(test_db):
    """A Tofa collection has no logo: that is a skip like square art on Jellyfin, never an
    upload that fails (every collection logo used to end as an error with a traceback)."""
    from types import SimpleNamespace

    from util.media_server.types import CAP_SQUAREART, MediaServerItem

    service = AssetUploadService(test_db)
    picky = SimpleNamespace(supports=lambda cap: False, takes_image=lambda item, kind: kind != "logo")
    plain = SimpleNamespace(supports=lambda cap: cap == CAP_SQUAREART)  # a client that never says: every kind but by capability
    collection = MediaServerItem(item_id="9485", item_type="collection", title="Alien Collection", client=picky)
    assert [k for k in ("poster", "background", "logo", "squareart") if service._item_supports_image_kind(collection, k)] == ["poster", "background"]
    collection.client = plain
    assert all(service._item_supports_image_kind(collection, k) for k in ("poster", "background", "logo", "squareart"))
    collection.client = None
    assert service._item_supports_image_kind(collection, "logo")


def test_single_uploads_do_not_run_the_pass(test_db, monkeypatch):
    service = AssetUploadService(test_db)
    hook = _RestHook()
    service._overlay_hook = hook
    monkeypatch.setattr(service, "_prepare_upload_context", lambda **_kwargs: ({"success": False, "error": "stop here"}, None, None, None))
    service.run_single_upload(media_type="movie", title="Film", year=2020)
    assert hook.runs == []


def test_manual_single_background_job_passes_dry_run_to_preupload(test_db, monkeypatch):
    """Manual single background jobs should propagate dry_run to preupload prep."""
    import modules.upload as upload_module

    captured = {"dry_run": None}

    job = Job(job_type="asset_upload_single", status="pending", progress=0, message="Queued")
    test_db.add(job)
    test_db.commit()
    job_id = job.id

    monkeypatch.setattr("modules.upload.SessionLocal", lambda: test_db)
    monkeypatch.setattr("modules.upload.add_job_log_handler", lambda *args, **kwargs: 1)
    monkeypatch.setattr("modules.upload.remove_job_log_handler", lambda *args, **kwargs: None)

    def _fake_preupload(_db, _job, _payload, dry_run=False, **_kwargs):
        captured["dry_run"] = dry_run
        return {
            "rename": {"matched": 2},
            "border": {"enabled": True, "changed": 1},
        }

    class _FakeAssetUploadService:
        def set_arr_instance_scope(self, _arr_instance=None):
            pass

        def __init__(self, _db, **_kwargs):
            pass

        def prepare_webhook_context(self, **kwargs):
            captured["targeted_context"] = kwargs
            return None

        def run_single_upload(self, **_kwargs):
            return {
                "success": True,
                "stats": {
                    "scanned": 1,
                    "matched": 1,
                    "uploaded": 0,
                    "would_upload": 1,
                    "plex_targets": 1,
                    "multi_library_assets": 0,
                    "skipped": 0,
                    "errors": 0,
                },
            }

    monkeypatch.setattr("modules.upload._run_webhook_preupload_rename_pass", _fake_preupload)
    monkeypatch.setattr("modules.upload.AssetUploadService", _FakeAssetUploadService)

    upload_module.run_plex_single_manual_background_job(
        job_id,
        {
            "media_type": "movie",
            "title": "The Matrix",
            "year": 1999,
            "tmdb_id": 603,
            "dry_run": True,
            "remove_overlay_label": False,
        },
    )

    refreshed = test_db.query(Job).filter(Job.id == job_id).first()
    assert refreshed is not None
    assert refreshed.status == "completed"
    assert captured["dry_run"] is True
    assert refreshed.message is not None
    assert "prep: rename matched 2, border would_change 1" in refreshed.message

    # Manual single upload should build a targeted (single-item) index, not a full scan.
    assert captured.get("targeted_context") is not None
    assert captured["targeted_context"]["tmdb_id"] == 603
    assert captured["targeted_context"]["title"] == "The Matrix"
    assert captured["targeted_context"]["year"] == 1999
    assert captured["targeted_context"]["media_type"] == "movie"
    assert captured["targeted_context"]["allow_full_fallback"] is True


def test_manual_single_background_job_follows_the_upload_artwork_setting(test_db, monkeypatch):
    import modules.upload as upload_module
    from models.setting import upsert_setting

    asked = []

    class _FakeAssetUploadService:
        def __init__(self, _db, **_kwargs):
            pass

        def prepare_webhook_context(self, **_kwargs):
            return None

        def run_single_upload(self, **kwargs):
            asked.append(kwargs["include_artwork"])
            artwork = {"scanned": 2, "uploaded_files": 2} if kwargs["include_artwork"] else {"scanned": 0}
            return {"success": True, "stats": {"scanned": 1, "matched": 1, "uploaded": 1, "uploaded_files": 1, "artwork": artwork}}

    monkeypatch.setattr("modules.upload.SessionLocal", lambda: test_db)
    monkeypatch.setattr("modules.upload.add_job_log_handler", lambda *args, **kwargs: 1)
    monkeypatch.setattr("modules.upload.remove_job_log_handler", lambda *args, **kwargs: None)
    placed_too = []  # the rename pass is told to place the artwork the upload will send
    monkeypatch.setattr("modules.upload._run_webhook_preupload_rename_pass", lambda *args, **kwargs: placed_too.append(kwargs["artwork"]) or {})
    monkeypatch.setattr("modules.upload.AssetUploadService", _FakeAssetUploadService)

    messages = []
    for setting in ("false", "true"):
        upsert_setting(test_db, "asset_upload_artwork", setting)
        job = Job(job_type="asset_upload_single", status="pending", progress=0, message="Queued")
        test_db.add(job)
        test_db.commit()
        job_id = job.id
        upload_module.run_plex_single_manual_background_job(job_id, {"media_type": "movie", "title": "The Matrix", "year": 1999, "tmdb_id": 603})
        messages.append(test_db.query(Job).filter(Job.id == job_id).first().message)

    assert asked == [False, True] and placed_too == [False, True]
    assert "artwork" not in messages[0]
    assert messages[1].endswith("The Matrix — 1 file(s): 1 uploaded | artwork 2 file(s): 2 uploaded")


def test_webhook_background_job_completes_with_warning_when_no_local_assets(test_db, monkeypatch):
    """Webhook background job should complete with warning when no local assets exist for the target."""
    import modules.upload as upload_module

    job = Job(job_type="asset_upload_webhook", status="pending", progress=0, message="Queued")
    test_db.add(job)
    test_db.commit()
    job_id = job.id

    monkeypatch.setattr("modules.upload.SessionLocal", lambda: test_db)
    monkeypatch.setattr("modules.upload.add_job_log_handler", lambda *args, **kwargs: 1)
    monkeypatch.setattr("modules.upload.remove_job_log_handler", lambda *args, **kwargs: None)
    monkeypatch.setattr("modules.upload.time.sleep", lambda _seconds: None)

    class _FakeAssetUploadService:
        run_calls = 0

        def __init__(self, _db, **_kwargs):
            pass

        def prepare_webhook_context(self, **_kwargs):
            return None

        def is_single_target_fully_cached(self, **_kwargs):
            return False

        def run_single_upload(self, **_kwargs):
            self.__class__.run_calls += 1
            return {
                "success": True,
                "stats": {
                    "scanned": 0,
                    "matched": 0,
                    "uploaded": 0,
                    "plex_targets": 0,
                    "multi_library_assets": 0,
                    "skipped": 0,
                    "errors": 0,
                },
            }

        def is_series_show_poster_cached(self, **_kwargs):
            return False

        def set_arr_instance_scope(self, _arr_instance=None):
            pass

        def invalidate_preflight_cache(self) -> None:
            pass

        def invalidate_arr_availability_cache(self) -> None:
            pass

        def invalidate_local_assets_cache(self) -> None:
            pass

        def _get_destination_dir(self):
            from pathlib import Path
            return Path("/tmp")

        def _get_local_assets(self, _destination):
            return [{"media_key": "placeholder", "asset_type": "main"}]

        def _select_local_assets_for_target(self, assets, **_kwargs):
            return assets

    monkeypatch.setattr("modules.upload.AssetUploadService", _FakeAssetUploadService)

    parsed_payload = {
        "media_type": "movie",
        "title": "No Match Movie",
        "year": 2026,
        "season_number": None,
    }

    upload_module.run_plex_webhook_background_job(
        job_id,
        parsed_payload,
        False,
        False,
        3,
        1,
    )

    refreshed = test_db.query(Job).filter(Job.id == job_id).first()
    assert refreshed is not None
    assert refreshed.status == "completed"
    assert "Webhook skipped (no local assets)" in (refreshed.message or "")
    assert refreshed.error in (None, "")
    assert _FakeAssetUploadService.run_calls == 1

    # The otherwise-silent no-asset outcome is now surfaced as a webhook stat.
    stats = upload_module._load_webhook_stats(test_db)
    assert stats["skipped_no_asset"] == 1


def test_webhook_background_job_completes_without_retry_on_matched_zero_upload(test_db, monkeypatch):
    """Webhook should treat matched zero-upload as already up-to-date without cache clearing or retry."""
    import modules.upload as upload_module

    job = Job(job_type="asset_upload_webhook", status="pending", progress=0, message="Queued")
    test_db.add(job)
    test_db.commit()
    job_id = job.id

    monkeypatch.setattr("modules.upload.SessionLocal", lambda: test_db)
    monkeypatch.setattr("modules.upload.add_job_log_handler", lambda *args, **kwargs: 1)
    monkeypatch.setattr("modules.upload.remove_job_log_handler", lambda *args, **kwargs: None)
    monkeypatch.setattr("modules.upload.time.sleep", lambda _seconds: None)

    class _FakeAssetUploadService:
        run_calls = 0
        clear_calls = 0

        def __init__(self, _db, **_kwargs):
            pass

        def prepare_webhook_context(self, **_kwargs):
            return None

        def is_single_target_fully_cached(self, **_kwargs):
            return False

        def run_single_upload(self, **_kwargs):
            self.__class__.run_calls += 1
            return {
                "success": True,
                "stats": {
                    "scanned": 1,
                    "matched": 1,
                    "uploaded": 0,
                    "plex_targets": 1,
                    "multi_library_assets": 0,
                    "skipped": 1,
                    "errors": 0,
                },
            }

        def clear_upload_cache_for_target(self, **_kwargs):
            self.__class__.clear_calls += 1
            return 1

        def is_series_show_poster_cached(self, **_kwargs):
            return False

        def set_arr_instance_scope(self, _arr_instance=None):
            pass

        def invalidate_preflight_cache(self) -> None:
            pass

        def invalidate_arr_availability_cache(self) -> None:
            pass

        def invalidate_local_assets_cache(self) -> None:
            pass

        def _get_destination_dir(self):
            from pathlib import Path
            return Path("/tmp")

        def _get_local_assets(self, _destination):
            return [{"media_key": "placeholder", "asset_type": "main"}]

        def _select_local_assets_for_target(self, assets, **_kwargs):
            return assets

    monkeypatch.setattr("modules.upload.AssetUploadService", _FakeAssetUploadService)

    parsed_payload = {
        "media_type": "movie",
        "title": "Retry Movie",
        "year": 2026,
        "season_number": None,
    }

    upload_module.run_plex_webhook_background_job(
        job_id,
        parsed_payload,
        False,
        False,
        3,
        1,
    )

    refreshed = test_db.query(Job).filter(Job.id == job_id).first()
    assert refreshed is not None
    assert refreshed.status == "completed"
    assert _FakeAssetUploadService.clear_calls == 0
    assert _FakeAssetUploadService.run_calls == 1


def test_webhook_background_job_short_circuits_when_target_is_fully_cached(test_db, monkeypatch):
    """Webhook background job should complete early without running upload when cache gate says target is already uploaded."""
    import modules.upload as upload_module

    job = Job(job_type="asset_upload_webhook", status="pending", progress=0, message="Queued")
    test_db.add(job)
    test_db.commit()
    job_id = job.id

    monkeypatch.setattr("modules.upload.SessionLocal", lambda: test_db)
    monkeypatch.setattr("modules.upload.add_job_log_handler", lambda *args, **kwargs: 1)
    monkeypatch.setattr("modules.upload.remove_job_log_handler", lambda *args, **kwargs: None)

    class _FakeAssetUploadService:
        run_calls = 0
        cache_checks = 0

        def __init__(self, _db, **_kwargs):
            pass

        def prepare_webhook_context(self, **_kwargs):
            return None

        def is_single_target_fully_cached(self, **_kwargs):
            self.__class__.cache_checks += 1
            return True

        def run_single_upload(self, **_kwargs):
            self.__class__.run_calls += 1
            return {
                "success": True,
                "stats": {
                    "scanned": 1,
                    "matched": 1,
                    "uploaded": 1,
                    "plex_targets": 1,
                    "multi_library_assets": 0,
                    "skipped": 0,
                    "errors": 0,
                },
            }

        def is_series_show_poster_cached(self, **_kwargs):
            return False

        def set_arr_instance_scope(self, _arr_instance=None):
            pass

        def invalidate_preflight_cache(self) -> None:
            pass

        def invalidate_arr_availability_cache(self) -> None:
            pass

        def invalidate_local_assets_cache(self) -> None:
            pass

        def _get_destination_dir(self):
            from pathlib import Path
            return Path("/tmp")

        def _get_local_assets(self, _destination):
            return [{"media_key": "placeholder", "asset_type": "main"}]

        def _select_local_assets_for_target(self, assets, **_kwargs):
            return assets

    monkeypatch.setattr("modules.upload.AssetUploadService", _FakeAssetUploadService)

    parsed_payload = {
        "media_type": "show",
        "title": "Family Guy",
        "year": 1999,
        "season_number": 24,
    }

    upload_module.run_plex_webhook_background_job(
        job_id,
        parsed_payload,
        False,
        True,
        3,
        1,
    )

    refreshed = test_db.query(Job).filter(Job.id == job_id).first()
    assert refreshed is not None
    assert refreshed.status == "completed"
    assert "Webhook skipped (already uploaded)" in (refreshed.message or "")
    assert _FakeAssetUploadService.cache_checks == 2
    assert _FakeAssetUploadService.run_calls == 0

    stats_setting = test_db.query(Setting).filter(Setting.key == "plex_webhook_stats").first()
    assert stats_setting is not None
    stats_payload = json.loads(stats_setting.value)
    assert int(stats_payload.get("skipped_cached", 0)) == 1


def test_webhook_background_job_series_season_runs_season_and_show_posters(test_db, monkeypatch):
    """A season webhook whose show poster is not current runs one pass: the show pass, which takes the season with it."""
    import modules.upload as upload_module

    job = Job(job_type="asset_upload_webhook", status="pending", progress=0, message="Queued")
    test_db.add(job)
    test_db.commit()
    job_id = job.id

    monkeypatch.setattr("modules.upload.SessionLocal", lambda: test_db)
    monkeypatch.setattr("modules.upload.add_job_log_handler", lambda *args, **kwargs: 1)
    monkeypatch.setattr("modules.upload.remove_job_log_handler", lambda *args, **kwargs: None)
    monkeypatch.setattr("modules.upload.time.sleep", lambda _seconds: None)

    class _FakeAssetUploadService:
        run_calls = []

        def __init__(self, _db, **_kwargs):
            pass

        def prepare_webhook_context(self, **_kwargs):
            return None

        def is_single_target_fully_cached(self, **_kwargs):
            return False

        def run_single_upload(self, **kwargs):
            self.__class__.run_calls.append(kwargs.get("season_number"))
            return {
                "success": True,
                "stats": {
                    "scanned": 1,
                    "matched": 1,
                    "uploaded": 1,
                    "plex_targets": 1,
                    "multi_library_assets": 0,
                    "skipped": 0,
                    "errors": 0,
                },
            }

        def is_series_show_poster_cached(self, **_kwargs):
            return False

        def set_arr_instance_scope(self, _arr_instance=None):
            pass

        def invalidate_preflight_cache(self) -> None:
            pass

        def invalidate_arr_availability_cache(self) -> None:
            pass

        def invalidate_local_assets_cache(self) -> None:
            pass

        def _get_destination_dir(self):
            from pathlib import Path
            return Path("/tmp")

        def _get_local_assets(self, _destination):
            return [{"media_key": "placeholder", "asset_type": "main"}]

        def _select_local_assets_for_target(self, assets, **_kwargs):
            return assets

    monkeypatch.setattr("modules.upload.AssetUploadService", _FakeAssetUploadService)

    parsed_payload = {
        "media_type": "show",
        "title": "A New Show",
        "year": 2026,
        "season_number": 1,
        "tmdb_id": None,
        "tvdb_id": 12345,
        "imdb_id": None,
    }

    upload_module.run_plex_webhook_background_job(
        job_id,
        parsed_payload,
        False,
        False,
        2,
        1,
    )

    refreshed = test_db.query(Job).filter(Job.id == job_id).first()
    assert refreshed is not None
    assert refreshed.status == "completed"
    assert _FakeAssetUploadService.run_calls == [None]


def test_webhook_background_job_series_season_cache_gate_requires_both_targets(test_db, monkeypatch):
    """Series season webhook cache gate should only short-circuit when season and show targets are both cached."""
    import modules.upload as upload_module

    job = Job(job_type="asset_upload_webhook", status="pending", progress=0, message="Queued")
    test_db.add(job)
    test_db.commit()
    job_id = job.id

    monkeypatch.setattr("modules.upload.SessionLocal", lambda: test_db)
    monkeypatch.setattr("modules.upload.add_job_log_handler", lambda *args, **kwargs: 1)
    monkeypatch.setattr("modules.upload.remove_job_log_handler", lambda *args, **kwargs: None)
    monkeypatch.setattr("modules.upload.time.sleep", lambda _seconds: None)

    class _FakeAssetUploadService:
        cache_calls = []
        run_calls = 0

        def __init__(self, _db, **_kwargs):
            pass

        def prepare_webhook_context(self, **_kwargs):
            return None

        def is_single_target_fully_cached(self, **kwargs):
            season_value = kwargs.get("season_number")
            self.__class__.cache_calls.append(season_value)
            return isinstance(season_value, int)

        def run_single_upload(self, **_kwargs):
            self.__class__.run_calls += 1
            return {
                "success": True,
                "stats": {
                    "scanned": 1,
                    "matched": 1,
                    "uploaded": 1,
                    "plex_targets": 1,
                    "multi_library_assets": 0,
                    "skipped": 0,
                    "errors": 0,
                },
            }

        def is_series_show_poster_cached(self, **_kwargs):
            return False

        def set_arr_instance_scope(self, _arr_instance=None):
            pass

        def invalidate_preflight_cache(self) -> None:
            pass

        def invalidate_arr_availability_cache(self) -> None:
            pass

        def invalidate_local_assets_cache(self) -> None:
            pass

        def _get_destination_dir(self):
            from pathlib import Path
            return Path("/tmp")

        def _get_local_assets(self, _destination):
            return [{"media_key": "placeholder", "asset_type": "main"}]

        def _select_local_assets_for_target(self, assets, **_kwargs):
            return assets

    monkeypatch.setattr("modules.upload.AssetUploadService", _FakeAssetUploadService)

    parsed_payload = {
        "media_type": "show",
        "title": "A New Show",
        "year": 2026,
        "season_number": 1,
        "tmdb_id": None,
        "tvdb_id": 12345,
        "imdb_id": None,
    }

    upload_module.run_plex_webhook_background_job(
        job_id,
        parsed_payload,
        False,
        False,
        2,
        1,
    )

    refreshed = test_db.query(Job).filter(Job.id == job_id).first()
    assert refreshed is not None
    assert refreshed.status == "completed"
    assert _FakeAssetUploadService.cache_calls == [1, None]
    assert _FakeAssetUploadService.run_calls > 0


def test_webhook_background_job_retry_rebuilds_targeted_index(test_db, monkeypatch):
    """On retry attempts, prepare_webhook_context() should be called again (not a full scan)
    so Plex can be re-queried in case it has now finished scanning the item."""
    import modules.upload as upload_module

    job = Job(job_type="asset_upload_webhook", status="pending", progress=0, message="Queued")
    test_db.add(job)
    test_db.commit()
    job_id = job.id

    monkeypatch.setattr("modules.upload.SessionLocal", lambda: test_db)
    monkeypatch.setattr("modules.upload.add_job_log_handler", lambda *args, **kwargs: 1)
    monkeypatch.setattr("modules.upload.remove_job_log_handler", lambda *args, **kwargs: None)
    monkeypatch.setattr("modules.upload.time.sleep", lambda _seconds: None)

    context_calls = []
    run_calls = []

    class _FakeAssetUploadService:
        ERROR_INDEX_BUILD_FAILED = "Unable to build Plex index from configured instances/libraries."

        def __init__(self, _db, **_kwargs):
            pass

        def prepare_webhook_context(self, **_kwargs):
            context_calls.append(1)
            return None

        def is_single_target_fully_cached(self, **_kwargs):
            return False

        def is_series_show_poster_cached(self, **_kwargs):
            return False

        def run_single_upload(self, **_kwargs):
            run_calls.append(1)
            # Fail on attempt 1 with a retryable preflight error, succeed on attempt 2.
            if len(run_calls) == 1:
                return {"success": False, "error": "Unable to build Plex index from configured instances/libraries."}
            return {
                "success": True,
                "stats": {
                    "scanned": 1,
                    "matched": 1,
                    "uploaded": 1,
                    "plex_targets": 1,
                    "multi_library_assets": 0,
                    "skipped": 0,
                    "errors": 0,
                },
            }

        def invalidate_arr_availability_cache(self) -> None:
            pass

        def arr_availability_was_incomplete(self) -> bool:
            return False

        def set_arr_instance_scope(self, _arr_instance=None):
            pass

        def invalidate_preflight_cache(self) -> None:
            pass

        def invalidate_local_assets_cache(self) -> None:
            pass

        def _get_destination_dir(self):
            from pathlib import Path
            return Path("/tmp")

        def _get_local_assets(self, _destination):
            return [{"media_key": "placeholder", "asset_type": "main"}]

        def _select_local_assets_for_target(self, assets, **_kwargs):
            return assets

    monkeypatch.setattr("modules.upload.AssetUploadService", _FakeAssetUploadService)

    parsed_payload = {
        "media_type": "movie",
        "title": "The Matrix",
        "year": 1999,
        "season_number": None,
        "tmdb_id": 603,
        "tvdb_id": None,
        "imdb_id": "tt0133093",
    }

    upload_module.run_plex_webhook_background_job(
        job_id,
        parsed_payload,
        False,
        False,
        2,   # 2 attempts
        1,
    )

    refreshed = test_db.query(Job).filter(Job.id == job_id).first()
    assert refreshed is not None
    assert refreshed.status == "completed"
    assert len(run_calls) == 2

    # prepare_webhook_context should have been called once for the initial build
    # and once again for the retry — not a full scan fallback.
    assert len(context_calls) == 2, (
        f"Expected prepare_webhook_context called twice (initial + retry), got {len(context_calls)}"
    )


# ---------------------------------------------------------------------------
# Webhook retries: don't reconnect to all ARR instances on Plex-scan-lag retries
# ---------------------------------------------------------------------------


def test_arr_availability_incomplete_flag_tracks_connection_failures(test_db, monkeypatch):
    import services.asset_upload as svc_mod

    service = AssetUploadService(test_db)
    monkeypatch.setattr(
        service,
        "_get_arr_instances",
        lambda key: (
            [{"name": "A", "url": "u1", "api_key": "k"}, {"name": "B", "url": "u2", "api_key": "k"}]
            if key == AssetUploadService.SETTING_RADARR_INSTANCES
            else []
        ),
    )

    class _FakeClient:
        def __init__(self, ok):
            self.connect_status = ok

        def get_parsed_media(self, include_unmonitored=True):
            return []

    # Second instance fails to connect -> build is incomplete.
    seq = []

    def _make(url, api_key, itype, logger=None):
        seq.append(1)
        return _FakeClient(len(seq) == 1)

    monkeypatch.setattr(svc_mod, "create_arr_client", _make)
    service._build_arr_availability_index(media_type_filter="movie")
    assert service.arr_availability_was_incomplete() is True

    # Both instances connect -> build is complete.
    monkeypatch.setattr(svc_mod, "create_arr_client", lambda *a, **k: _FakeClient(True))
    service._build_arr_availability_index(media_type_filter="movie")
    assert service.arr_availability_was_incomplete() is False


def test_arr_availability_scope_limits_to_firing_instance(test_db, monkeypatch):
    import services.asset_upload as svc_mod

    service = AssetUploadService(test_db)
    monkeypatch.setattr(
        service,
        "_get_arr_instances",
        lambda key: (
            [{"name": "Sonarr", "url": "u-sonarr", "api_key": "k"},
             {"name": "Sonarr 4k", "url": "u-sonarr4k", "api_key": "k"}]
            if key == AssetUploadService.SETTING_SONARR_INSTANCES
            else []
        ),
    )

    class _FakeClient:
        connect_status = True

        def get_parsed_media(self, include_unmonitored=True):
            return []

    calls: list[str] = []

    def _make(url, api_key, itype, logger=None):
        calls.append(url)
        return _FakeClient()

    monkeypatch.setattr(svc_mod, "create_arr_client", _make)

    # No scope -> every Sonarr instance is queried.
    service._build_arr_availability_index(media_type_filter="show")
    assert calls == ["u-sonarr", "u-sonarr4k"]

    # Scope to the firing instance -> only that instance is connected to.
    calls.clear()
    service.set_arr_instance_scope("Sonarr")
    service._build_arr_availability_index(media_type_filter="show")
    assert calls == ["u-sonarr"]

    # An unknown scope falls back to all instances (never connects to nothing).
    calls.clear()
    service.set_arr_instance_scope("Nonexistent")
    service._build_arr_availability_index(media_type_filter="show")
    assert calls == ["u-sonarr", "u-sonarr4k"]


def _run_retry_job_counting_invalidations(test_db, monkeypatch, incomplete):
    import modules.upload as upload_module

    job = Job(job_type="asset_upload_webhook", status="pending", progress=0, message="Queued")
    test_db.add(job)
    test_db.commit()
    job_id = job.id

    monkeypatch.setattr("modules.upload.SessionLocal", lambda: test_db)
    monkeypatch.setattr("modules.upload.add_job_log_handler", lambda *a, **k: 1)
    monkeypatch.setattr("modules.upload.remove_job_log_handler", lambda *a, **k: None)
    monkeypatch.setattr("modules.upload.time.sleep", lambda _s: None)

    runs = []
    invalidations = []

    class _Fake:
        ERROR_INDEX_BUILD_FAILED = "Unable to build Plex index from configured instances/libraries."

        def __init__(self, _db, **k):
            pass

        def set_arr_instance_scope(self, _arr_instance=None):
            pass

        def prepare_webhook_context(self, **k):
            return None

        def is_single_target_fully_cached(self, **k):
            return False

        def is_series_show_poster_cached(self, **k):
            return False

        def run_single_upload(self, **k):
            runs.append(1)
            if len(runs) == 1:
                return {"success": False, "error": _Fake.ERROR_INDEX_BUILD_FAILED}
            return {
                "success": True,
                "stats": {"scanned": 1, "matched": 1, "uploaded": 1,
                          "plex_targets": 1, "multi_library_assets": 0,
                          "skipped": 0, "errors": 0},
            }

        def invalidate_arr_availability_cache(self):
            invalidations.append(1)

        def arr_availability_was_incomplete(self):
            return incomplete

        def invalidate_preflight_cache(self):
            pass

        def invalidate_local_assets_cache(self):
            pass

        def _get_destination_dir(self):
            from pathlib import Path
            return Path("/tmp")

        def _get_local_assets(self, _d):
            return [{"media_key": "x", "asset_type": "main"}]

        def _select_local_assets_for_target(self, a, **k):
            return a

    monkeypatch.setattr("modules.upload.AssetUploadService", _Fake)
    upload_module.run_plex_webhook_background_job(
        job_id,
        {"media_type": "movie", "title": "X", "year": 2020, "season_number": None, "tmdb_id": 1},
        False, False, 2, 1,
    )
    return len(invalidations)


def test_webhook_retry_skips_arr_reconnect_when_availability_complete(test_db, monkeypatch):
    # End-of-job cleanup always invalidates once; with a complete availability build
    # the retry adds no extra invalidation (i.e. no reconnect to all ARR instances).
    assert _run_retry_job_counting_invalidations(test_db, monkeypatch, incomplete=False) == 1


def test_webhook_retry_rebuilds_arr_when_availability_was_incomplete(test_db, monkeypatch):
    # A prior incomplete build -> retry invalidates (1) + end-of-job cleanup (1) = 2.
    assert _run_retry_job_counting_invalidations(test_db, monkeypatch, incomplete=True) == 2


def _season_gate_service(state, season_stats):
    """Series webhook in bootstrap mode whose requested season poster is missing until the rename pass places it."""

    class _FakeAssetUploadService:
        run_calls = []

        def __init__(self, _db, **_kwargs):
            pass

        def prepare_webhook_context(self, **_kwargs):
            return None

        def is_single_target_fully_cached(self, **_kwargs):
            return False

        def is_series_show_poster_cached(self, **_kwargs):
            return False

        def run_single_upload(self, **kwargs):
            season = kwargs.get("season_number")
            self.__class__.run_calls.append(season)
            stats = season_stats(season)
            return {"success": True, "stats": {"plex_targets": 1, "multi_library_assets": 0, "skipped": 0, "errors": 0, **stats}}

        def set_arr_instance_scope(self, _arr_instance=None):
            pass

        def invalidate_preflight_cache(self) -> None:
            pass

        def invalidate_arr_availability_cache(self) -> None:
            pass

        def invalidate_local_assets_cache(self) -> None:
            pass

        def _get_destination_dir(self):
            return Path("/tmp")

        def _get_local_assets(self, _destination):
            return [{"media_key": "placeholder", "asset_type": "main"}]

        def _select_local_assets_for_target(self, assets, **kwargs):
            if kwargs.get("season_number") == 4 and not state["season_placed"]:
                return []
            return assets

    return _FakeAssetUploadService


def _run_season_gate_job(test_db, monkeypatch, service_cls, rename_result, places_season):
    import modules.upload as upload_module

    job = Job(job_type="asset_upload_webhook", status="pending", progress=0, message="Queued")
    test_db.add(job)
    test_db.commit()
    job_id = job.id

    monkeypatch.setattr("modules.upload.SessionLocal", lambda: test_db)
    monkeypatch.setattr("modules.upload.add_job_log_handler", lambda *args, **kwargs: 1)
    monkeypatch.setattr("modules.upload.remove_job_log_handler", lambda *args, **kwargs: None)
    monkeypatch.setattr("modules.upload.time.sleep", lambda _seconds: None)
    monkeypatch.setattr("modules.upload.AssetUploadService", service_cls)

    state = rename_result["state"]

    def _fake_rename(_db, _job, _payload, dry_run=False, **_kwargs):
        state["rename_calls"] += 1
        state["season_placed"] = places_season
        return {"rename": {"attempted": True, "matched": 1 if places_season else 0}, "border": {"enabled": False}}

    monkeypatch.setattr("modules.upload._run_webhook_preupload_rename_pass", _fake_rename)

    upload_module.run_plex_webhook_background_job(
        job_id,
        {"media_type": "show", "title": "The Diplomat (US)", "year": 2023, "season_number": 4, "tmdb_id": None, "tvdb_id": 415239, "imdb_id": None},
        False,
        True,
        2,
        1,
    )
    return test_db.query(Job).filter(Job.id == job_id).first()


def test_webhook_runs_rename_pass_when_only_the_new_season_poster_is_missing(test_db, monkeypatch):
    """A show poster already on disk must not skip the rename pass that places the new season's poster."""
    state = {"season_placed": False, "rename_calls": 0}

    def _stats(_season):
        return {"scanned": 2, "matched": 2, "uploaded": 1}

    service_cls = _season_gate_service(state, _stats)
    refreshed = _run_season_gate_job(test_db, monkeypatch, service_cls, {"state": state}, places_season=True)

    assert refreshed.status == "completed"
    assert state["rename_calls"] == 1
    assert service_cls.run_calls == [None]
    assert "Webhook upload complete" in (refreshed.message or "")
    assert "no local poster" not in (refreshed.message or "")


def test_webhook_names_the_missing_season_poster_when_no_drive_has_it(test_db, monkeypatch):
    """When the rename pass finds no source for the season, the outcome says which poster is missing."""
    state = {"season_placed": False, "rename_calls": 0}

    def _stats(_season):
        return {"scanned": 2, "matched": 2, "uploaded": 0}

    service_cls = _season_gate_service(state, _stats)
    refreshed = _run_season_gate_job(test_db, monkeypatch, service_cls, {"state": state}, places_season=False)

    assert refreshed.status == "completed"
    assert state["rename_calls"] == 1
    assert service_cls.run_calls == [None]
    assert "Webhook skipped (no local poster)" in (refreshed.message or "")
    assert "Season 04" in (refreshed.message or "")
    assert "performed no upload" not in (refreshed.message or "")


def test_webhook_no_poster_message_says_what_was_actually_found():
    """The skipped message names the real cause instead of guessing at a missing drive."""
    from modules.upload import _no_poster_reason

    item = "The Beast (2024)"
    no_match = _no_poster_reason(item, {"rename": {"attempted": True, "matched": 0}})
    assert no_match == "Your drives have no poster for The Beast (2024) yet. A later run uploads it once one is added."
    assert "Drive Priority" not in no_match and "destination" not in no_match

    source_error = "Drive priority list is empty. Add source drives in Asset Manager → Drive Priority tab."
    assert _no_poster_reason(item, {"source_error": source_error, "rename": {"matched": 0}}).endswith(source_error)
    assert "boom" in _no_poster_reason(item, {"rename": {"matched": 0, "error": "boom"}})
    assert "was not placed" in _no_poster_reason(item, {"rename": {"matched": 1}})
    assert "'Rename posters before upload' is off" in _no_poster_reason(item, drives_searched=False)


def test_webhook_with_no_poster_in_any_drive_sends_the_plain_skipped_message(test_db, monkeypatch):
    """No drive has the poster: the notification says so, with the year, and gives no setup advice."""
    sent = []
    monkeypatch.setattr("modules.upload.send_notification", lambda _db, **kwargs: sent.append(kwargs))
    state = {"season_placed": False, "rename_calls": 0}
    service_cls = _season_gate_service(state, lambda _season: {"scanned": 0, "matched": 0, "uploaded": 0})
    service_cls._select_local_assets_for_target = lambda self, assets, **_kwargs: []

    refreshed = _run_season_gate_job(test_db, monkeypatch, service_cls, {"state": state}, places_season=False)

    assert refreshed.status == "completed"
    assert service_cls.run_calls == []
    assert len(sent) == 1
    assert sent[0]["title"] == "Asset Upload Skipped"
    assert sent[0]["description"] == (
        "Your drives have no poster for The Diplomat (US) (2023) Season 04 yet. A later run uploads it once one is added."
    )
    assert sent[0]["description"] in (refreshed.message or "")


# ---------------------------------------------------------------------------
# Webhook retries: a second media server that has not scanned the item yet
# ---------------------------------------------------------------------------


class _PendingServerFakeService:
    """Webhook-job fake for the pending-server tests; subclasses set upload + pending behavior."""

    ERROR_INDEX_BUILD_FAILED = "Unable to build Plex index from configured instances/libraries."

    def __init__(self, _db, **_kwargs):
        pass

    def prepare_webhook_context(self, **_kwargs):
        return None

    def is_single_target_fully_cached(self, **_kwargs):
        return False

    def is_series_show_poster_cached(self, **_kwargs):
        return False

    def invalidate_arr_availability_cache(self) -> None:
        pass

    def arr_availability_was_incomplete(self) -> bool:
        return False

    def set_arr_instance_scope(self, _arr_instance=None):
        pass

    def invalidate_preflight_cache(self) -> None:
        pass

    def invalidate_local_assets_cache(self) -> None:
        pass

    def _get_destination_dir(self):
        return Path("/tmp")

    def _get_local_assets(self, _destination):
        return [{"media_key": "placeholder", "asset_type": "main"}]

    def _select_local_assets_for_target(self, assets, **_kwargs):
        return assets


def _single_upload_result(*, uploaded: int) -> dict:
    return {
        "success": True,
        "stats": {
            "scanned": 1,
            "matched": 1,
            "uploaded": uploaded,
            "uploaded_files": uploaded,
            "already_current": 1 - uploaded,
            "plex_targets": 1,
            "multi_library_assets": 0,
            "skipped": 0,
            "errors": 0,
        },
    }


def _queue_webhook_job(test_db, monkeypatch) -> int:
    job = Job(job_type="asset_upload_webhook", status="pending", progress=0, message="Queued")
    test_db.add(job)
    test_db.commit()
    monkeypatch.setattr("modules.upload.SessionLocal", lambda: test_db)
    monkeypatch.setattr("modules.upload.add_job_log_handler", lambda *args, **kwargs: 1)
    monkeypatch.setattr("modules.upload.remove_job_log_handler", lambda *args, **kwargs: None)
    monkeypatch.setattr("modules.upload.time.sleep", lambda _seconds: None)
    return job.id


_PENDING_PAYLOAD = {"media_type": "movie", "title": "Verity", "year": 2026, "season_number": None, "tmdb_id": 1}


def test_webhook_keeps_retrying_for_a_server_that_has_not_scanned_the_item(test_db, monkeypatch):
    """Plex uploads on attempt 1 while Jellyfin has no item yet: the job retries for Jellyfin
    instead of completing on the first upload, and finishes clean once Jellyfin has it."""
    import modules.upload as upload_module

    job_id = _queue_webhook_job(test_db, monkeypatch)
    context_calls: list = []
    run_calls: list = []

    class _Fake(_PendingServerFakeService):
        def prepare_webhook_context(self, **_kwargs):
            context_calls.append(1)
            return None

        def webhook_pending_servers(self):
            return ["Jellyfin (Movies)"] if len(context_calls) < 2 else []

        def run_single_upload(self, **_kwargs):
            run_calls.append(1)
            return _single_upload_result(uploaded=1)

    monkeypatch.setattr("modules.upload.AssetUploadService", _Fake)

    upload_module.run_plex_webhook_background_job(job_id, dict(_PENDING_PAYLOAD), False, False, 3, 1)

    refreshed = test_db.query(Job).filter(Job.id == job_id).first()
    assert refreshed.status == "completed"
    assert len(run_calls) == 2
    assert len(context_calls) == 2
    assert "not scanned yet" not in (refreshed.message or "")


def test_webhook_completes_and_names_the_server_that_never_scanned_the_item(test_db, monkeypatch):
    """When the second server never shows the item, the job uses every attempt, completes,
    reports the attempt that uploaded (not the later 'already current' pass), and names the server."""
    import modules.upload as upload_module

    job_id = _queue_webhook_job(test_db, monkeypatch)
    run_calls: list = []

    class _Fake(_PendingServerFakeService):
        def webhook_pending_servers(self):
            return ["Jellyfin (Movies)"]

        def run_single_upload(self, **_kwargs):
            run_calls.append(1)
            return _single_upload_result(uploaded=1 if len(run_calls) == 1 else 0)

    monkeypatch.setattr("modules.upload.AssetUploadService", _Fake)

    upload_module.run_plex_webhook_background_job(job_id, dict(_PENDING_PAYLOAD), False, False, 3, 1)

    refreshed = test_db.query(Job).filter(Job.id == job_id).first()
    assert refreshed.status == "completed"
    assert len(run_calls) == 3
    assert "1 uploaded" in refreshed.message
    assert "Jellyfin (Movies) not scanned yet" in refreshed.message


def test_webhook_waits_for_a_server_that_did_not_answer_and_finishes_once_it_does(test_db, monkeypatch):
    """Jellyfin uploads on attempt 1 while Plex does not answer: the job asks Plex again
    instead of failing, and finishes clean once Plex answers."""
    import modules.upload as upload_module

    job_id = _queue_webhook_job(test_db, monkeypatch)
    context_calls: list = []
    infos: list = []
    monkeypatch.setattr(upload_module, "log_info", lambda tag, message, **kw: infos.append(message))

    class _Fake(_PendingServerFakeService):
        def prepare_webhook_context(self, **_kwargs):
            context_calls.append(1)
            return None

        def _silent(self):
            return ["Plex 'P'"] if len(context_calls) < 2 else []

        webhook_pending_servers = unanswered_servers = _silent

        def run_single_upload(self, **_kwargs):
            return _single_upload_result(uploaded=1)

    monkeypatch.setattr("modules.upload.AssetUploadService", _Fake)

    upload_module.run_plex_webhook_background_job(job_id, dict(_PENDING_PAYLOAD), False, False, 3, 1)

    refreshed = test_db.query(Job).filter(Job.id == job_id).first()
    assert refreshed.status == "completed"
    assert "did not answer" not in refreshed.message
    assert "Waiting for Plex 'P' to answer; looking again in 1s (attempt 1 of 3)" in infos


def test_webhook_completes_and_names_the_server_that_never_answered(test_db, monkeypatch):
    """The service stops waiting for a silent server after its asks are used up; the job then
    completes on what the other server took and names the silent one."""
    import modules.upload as upload_module

    job_id = _queue_webhook_job(test_db, monkeypatch)
    run_calls: list = []
    errors: list = []
    monkeypatch.setattr(upload_module, "log_error", lambda tag, message, **kw: errors.append(message))

    class _Fake(_PendingServerFakeService):
        def webhook_pending_servers(self):
            return ["Plex 'P'"] if len(run_calls) < 2 else []

        def unanswered_servers(self):
            return ["Plex 'P'"]

        def run_single_upload(self, **_kwargs):
            run_calls.append(1)
            return _single_upload_result(uploaded=1 if len(run_calls) == 1 else 0)

    monkeypatch.setattr("modules.upload.AssetUploadService", _Fake)

    upload_module.run_plex_webhook_background_job(job_id, dict(_PENDING_PAYLOAD), False, False, 5, 1)

    refreshed = test_db.query(Job).filter(Job.id == job_id).first()
    assert refreshed.status == "completed"
    assert len(run_calls) == 2
    assert "1 uploaded" in refreshed.message
    assert refreshed.message.endswith("; Plex 'P' did not answer")
    assert "not scanned yet" not in refreshed.message
    assert any(e.startswith("Plex 'P' did not answer, so nothing was sent there for Verity (2026)") for e in errors)


def test_webhook_fails_naming_the_server_when_no_server_answered(test_db, monkeypatch):
    import modules.upload as upload_module

    job_id = _queue_webhook_job(test_db, monkeypatch)
    failed: list = []
    errors: list = []
    monkeypatch.setattr(upload_module, "send_notification", lambda *a, **k: None)
    monkeypatch.setattr(upload_module, "send_major_error_notification", lambda *a, **k: None)
    monkeypatch.setattr(upload_module, "_mark_job_failed", lambda db, **kw: failed.append(kw["error_message"]))
    monkeypatch.setattr(upload_module, "log_error", lambda tag, message, **kw: errors.append(message))

    class _Fake(_PendingServerFakeService):
        def unanswered_servers(self):
            return ["Plex 'P'"]

        def run_single_upload(self, **_kwargs):
            return {"success": True, "stats": {"scanned": 1, "matched": 0, "uploaded": 0}}

    monkeypatch.setattr("modules.upload.AssetUploadService", _Fake)

    upload_module.run_plex_webhook_background_job(job_id, dict(_PENDING_PAYLOAD), False, False, 2, 1)

    assert failed == ["No server match found after 2 attempt(s) for movie: Verity; Plex 'P' did not answer"]
    assert "Webhook failed after retries: Plex 'P' did not answer, and no other server had Verity (2026)" in errors


def test_webhook_wait_text_tells_scanning_loading_and_silent_servers_apart():
    from modules.upload import _webhook_wait_text

    class _Service:
        def webhook_loading_servers(self):
            return ["Plex 'L' / Movies"]

        def unanswered_servers(self):
            return ["Plex 'P'"]

    pending = ["Jellyfin 'J' / Movies", "Plex 'L' / Movies", "Plex 'P'"]
    assert _webhook_wait_text(_Service(), pending, "Heat (1995)") == (
        "Jellyfin 'J' / Movies to scan Heat (1995) and Plex 'L' / Movies to finish loading it and Plex 'P' to answer"
    )
    assert _webhook_wait_text(_Service(), ["Plex 'P'"], "Heat (1995)") == "Plex 'P' to answer"


def test_webhook_cache_gate_does_not_skip_while_a_server_is_pending(test_db, monkeypatch):
    """A re-fired webhook with Plex already cached still runs when Jellyfin has no item yet."""
    import modules.upload as upload_module

    job_id = _queue_webhook_job(test_db, monkeypatch)
    run_calls: list = []

    class _Fake(_PendingServerFakeService):
        def is_single_target_fully_cached(self, **_kwargs):
            return True

        def webhook_pending_servers(self):
            return ["Jellyfin (Movies)"] if not run_calls else []

        def run_single_upload(self, **_kwargs):
            run_calls.append(1)
            return _single_upload_result(uploaded=1)

    monkeypatch.setattr("modules.upload.AssetUploadService", _Fake)

    upload_module.run_plex_webhook_background_job(job_id, dict(_PENDING_PAYLOAD), False, False, 2, 1)

    refreshed = test_db.query(Job).filter(Job.id == job_id).first()
    assert refreshed.status == "completed"
    assert len(run_calls) == 1


def test_webhook_passes_the_imported_movie_file_to_the_service(test_db, monkeypatch):
    """A Radarr payload's movie file reaches the service, so a Jellyfin item still on the
    old file is treated as stale and the job waits for the rescanned one."""
    import modules.upload as upload_module

    job_id = _queue_webhook_job(test_db, monkeypatch)
    captured: dict = {}

    class _Fake(_PendingServerFakeService):
        def set_expected_movie_file(self, path):
            captured["file"] = path

        def webhook_pending_servers(self):
            return []

        def run_single_upload(self, **_kwargs):
            return _single_upload_result(uploaded=1)

    monkeypatch.setattr("modules.upload.AssetUploadService", _Fake)
    payload = {
        **_PENDING_PAYLOAD,
        "source": "radarr",
        "movie_file_path": "/movies/Verity (2026)/Verity (2026) Bluray-1080p.mkv",
    }

    upload_module.run_plex_webhook_background_job(job_id, payload, False, False, 1, 1)

    refreshed = test_db.query(Job).filter(Job.id == job_id).first()
    assert refreshed.status == "completed"
    assert captured["file"] == "/movies/Verity (2026)/Verity (2026) Bluray-1080p.mkv"


def test_webhook_retry_searches_only_the_servers_still_waiting(test_db, monkeypatch):
    """Plex has the item on attempt 1, Jellyfin has not scanned it: the retry asks Jellyfin only,
    and the job's result still counts Plex's match from the first attempt."""
    import modules.upload as upload_module

    job_id = _queue_webhook_job(test_db, monkeypatch)
    context_calls: list = []
    attempts_seen: list = []

    class _Fake(_PendingServerFakeService):
        def prepare_webhook_context(self, **kwargs):
            context_calls.append(kwargs.get("only_instances"))
            return None

        def webhook_pending_servers(self):
            return ["Jellyfin 'J' / Movies"] if len(context_calls) < 2 else []

        def webhook_pending_instances(self):
            return ["J"] if len(context_calls) < 2 else []

        def run_single_upload(self, **_kwargs):
            attempts_seen.append(len(context_calls))
            # attempt 1: Plex matched, already current; attempt 2: only Jellyfin, uploaded
            return _single_upload_result(uploaded=0 if len(context_calls) < 2 else 1)

    monkeypatch.setattr("modules.upload.AssetUploadService", _Fake)
    upload_module.run_plex_webhook_background_job(job_id, dict(_PENDING_PAYLOAD), False, False, 3, 1)

    refreshed = test_db.query(Job).filter(Job.id == job_id).first()
    assert refreshed.status == "completed"
    assert context_calls == [None, ["J"]]
    assert attempts_seen == [1, 2]
    assert "2 matched" in (refreshed.message or "") or "1 uploaded" in (refreshed.message or "")


def test_merge_carried_stats_adds_settled_servers_and_keeps_scanned():
    from modules.upload import _merge_carried_stats

    carried = {"scanned": 1, "matched": 1, "uploaded": 0, "already_current": 1, "plex_targets": 1,
               "artwork": {"scanned": 2, "uploaded": 1, "uploaded_files": 1, "already_current": 0, "by_type": {"background": 1}}}
    stats = {"scanned": 1, "matched": 1, "uploaded": 1, "already_current": 0, "plex_targets": 1}
    art = {"scanned": 2, "uploaded": 1, "uploaded_files": 1, "already_current": 0, "by_type": {"background": 1, "logo": 1}}
    merged, merged_art, unmatched = _merge_carried_stats(carried, stats, art, {"no_match": 3})
    assert merged == {"scanned": 1, "matched": 2, "uploaded": 1, "already_current": 1, "plex_targets": 2}
    assert merged_art["uploaded"] == 2 and merged_art["scanned"] == 2 and merged_art["by_type"] == {"background": 2, "logo": 1}
    assert unmatched == {"no_match": 0}


def test_webhook_waits_for_the_edition_aware_server_after_another_server_uploaded(test_db, monkeypatch):
    """Jellyfin took the poster on attempt 1 while Plex still lacked the new edition item.
    The job must wait for Plex instead of finishing on Jellyfin's upload."""
    import modules.upload as upload_module

    job_id = _queue_webhook_job(test_db, monkeypatch)
    run_calls: list = []

    class _Fake(_PendingServerFakeService):
        def webhook_pending_servers(self):
            return []

        def webhook_edition_pending(self):
            return "Plex / Movies" if len(run_calls) < 2 else ""

        def run_single_upload(self, **_kwargs):
            run_calls.append(1)
            return _single_upload_result(uploaded=1)

    monkeypatch.setattr("modules.upload.AssetUploadService", _Fake)

    upload_module.run_plex_webhook_background_job(job_id, dict(_PENDING_PAYLOAD), False, False, 3, 1)

    refreshed = test_db.query(Job).filter(Job.id == job_id).first()
    assert refreshed.status == "completed"
    assert len(run_calls) == 2


def test_webhook_logs_the_overlay_summary_before_its_section_end(test_db, monkeypatch):
    import modules.upload as upload_module

    job_id = _queue_webhook_job(test_db, monkeypatch)
    order: list = []

    class _Fake(_PendingServerFakeService):
        def webhook_pending_servers(self):
            return []

        def run_single_upload(self, **_kwargs):
            return _single_upload_result(uploaded=1)

        def finish_overlays(self):
            order.append("overlay summary")

    monkeypatch.setattr("modules.upload.AssetUploadService", _Fake)
    monkeypatch.setattr("modules.upload.log_success", lambda _tag, message, **_kw: order.append(message))
    monkeypatch.setattr("modules.upload.log_section_end", lambda _tag, message, **_kw: order.append(message))

    upload_module.run_plex_webhook_background_job(job_id, dict(_PENDING_PAYLOAD), False, False, 3, 1)

    assert order[:3] == ["overlay summary", "Webhook finished for Verity (2026)", "Webhook Upload Complete"]


def test_webhook_waits_for_a_server_that_is_still_loading_the_item(test_db, monkeypatch):
    import modules.upload as upload_module

    job_id = _queue_webhook_job(test_db, monkeypatch)
    searches: list = []
    lines: list = []

    class _Fake(_PendingServerFakeService):
        def prepare_webhook_context(self, **_kwargs):
            searches.append(1)
            return None

        def webhook_pending_servers(self):
            return ["Plex / Movies"] if len(searches) < 2 else []

        def webhook_loading_servers(self):
            return self.webhook_pending_servers()

        def run_single_upload(self, **_kwargs):
            result = _single_upload_result(uploaded=1 if len(searches) > 1 else 0)
            if len(searches) < 2:
                result["stats"].update(matched=0, already_current=0)  # the loading item is no target yet
            return result

    monkeypatch.setattr("modules.upload.AssetUploadService", _Fake)
    monkeypatch.setattr("modules.upload.log_info", lambda _tag, message, **_kw: lines.append(message))

    upload_module.run_plex_webhook_background_job(job_id, dict(_PENDING_PAYLOAD), False, False, 3, 1)

    refreshed = test_db.query(Job).filter(Job.id == job_id).first()
    assert refreshed.status == "completed" and len(searches) == 2
    assert "Waiting for Plex / Movies to finish loading Verity (2026); looking again in 1s (attempt 1 of 3)" in lines
    assert not any(line.startswith("No media server has") for line in lines)
    assert "still loading" not in (refreshed.message or "")


def _ready_after(searches_until_ready, events):
    """A service whose targeted search finds the title on a server from the nth search on."""

    class _Fake(_PendingServerFakeService):
        searches = 0

        def prepare_webhook_context(self, **_kwargs):
            type(self).searches += 1
            events.append("search")
            return None

        def webhook_found_servers(self):
            return ["Plex / Movies"] if type(self).searches >= searches_until_ready else []

        def webhook_pending_servers(self):
            return []

        def run_single_upload(self, **_kwargs):
            events.append("upload")
            return _single_upload_result(uploaded=1)

    return _Fake


def _run_settle_job(test_db, monkeypatch, fake, events, *, limit=90, arrived_seconds_ago=0):
    from datetime import datetime, timedelta, timezone
    import modules.upload as upload_module

    job_id = _queue_webhook_job(test_db, monkeypatch)
    if arrived_seconds_ago:
        job = test_db.query(Job).filter(Job.id == job_id).first()
        job.started_at = datetime.now(timezone.utc) - timedelta(seconds=arrived_seconds_ago)
        test_db.commit()
    monkeypatch.setattr("modules.upload.PLEX_WEBHOOK_SETTLE_SECONDS", limit)
    monkeypatch.setattr("modules.upload.AssetUploadService", fake)
    monkeypatch.setattr("modules.upload.time.sleep", lambda seconds: events.append(seconds))
    upload_module.run_plex_webhook_background_job(job_id, dict(_PENDING_PAYLOAD), False, False, 3, 1)
    assert test_db.query(Job).filter(Job.id == job_id).first().status == "completed"
    return events[:events.index("upload")]


def test_webhook_starts_the_moment_a_server_has_the_item_ready(test_db, monkeypatch):
    """No fixed pause: the job looks every few seconds and goes as soon as a server has the title."""
    events: list = []
    lines: list = []
    monkeypatch.setattr("modules.upload.log_info", lambda _tag, message, **_kw: lines.append(message))

    before_upload = _run_settle_job(test_db, monkeypatch, _ready_after(3, events), events)

    # two looks that find nothing, each followed by one-second steps (so a stop is noticed), the look
    # that finds it, then the job's own search
    assert before_upload == ["search", 1, 1, 1, 1, 1, "search", 1, 1, 1, 1, 1, "search", "search"]
    waiting = [line for line in lines if line.startswith("Waiting for")]
    assert len(waiting) == 1  # said once, not at every look
    assert waiting[0].startswith("Waiting for a media server to list Verity (2026); looking every 5s, for up to ")


def test_webhook_does_not_wait_when_a_server_already_has_the_item(test_db, monkeypatch):
    events: list = []
    assert _run_settle_job(test_db, monkeypatch, _ready_after(1, events), events) == ["search", "search"]


def test_webhook_stops_waiting_at_the_limit_and_lets_the_retries_take_over(test_db, monkeypatch):
    events: list = []
    before_upload = _run_settle_job(test_db, monkeypatch, _ready_after(99, events), events, arrived_seconds_ago=120)
    assert before_upload == ["search", "search"]  # past the limit already: one look, then straight on


def test_a_retry_wait_ends_as_soon_as_the_waited_for_server_is_ready(test_db):
    """Thirty seconds is the longest a retry waits, not how long it always waits."""
    import modules.upload as upload_module

    looks: list = []
    steps: list = []

    class _Service:
        quiet_targeted_logging = False

        def prepare_webhook_context(self, **kwargs):
            looks.append((kwargs.get("only_instances"), self.quiet_targeted_logging))
            return None

        def webhook_found_servers(self):
            return ["Plex / Movies"] if len(looks) >= 2 else []

    import pytest
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(upload_module.time, "sleep", lambda seconds: steps.append(seconds))
        patch.setattr(upload_module, "check_cancelled", lambda _job_id: None)
        upload_module._wait_for_a_server(1, _Service(), dict(_PENDING_PAYLOAD), "movie", 30, ["P"])
        assert steps == [1] * 10 and looks == [(["P"], True), (["P"], True)]  # ready at the second look, 10s in

        steps.clear(); looks.clear()
        upload_module._wait_for_a_server(1, _Service(), dict(_PENDING_PAYLOAD), "movie", 3)
        assert steps == [1] * 3 and looks == []  # a wait shorter than one look just waits


def test_a_retry_wait_line_says_how_often_it_looks():
    """The wait ends as soon as the server is ready, so the line gives the pace and the limit."""
    from modules.upload import _looking_text

    assert _looking_text(30) == "looking every 5s, for up to 30s"
    assert _looking_text(5) == "looking again in 5s" and _looking_text(1) == "looking again in 1s"


def test_webhook_settle_time_counts_the_time_spent_in_the_queue():
    from datetime import datetime, timedelta, timezone
    from types import SimpleNamespace
    from modules.upload import _webhook_settle_wait_seconds

    def job(seconds_ago):
        return SimpleNamespace(started_at=datetime.now(timezone.utc) - timedelta(seconds=seconds_ago))

    assert _webhook_settle_wait_seconds(job(0), 0) == 0
    assert _webhook_settle_wait_seconds(job(5), 60) == 55
    assert _webhook_settle_wait_seconds(job(90), 60) == 0
    assert _webhook_settle_wait_seconds(job(-30), 60) == 60  # a clock that disagrees never stretches the wait
    assert _webhook_settle_wait_seconds(SimpleNamespace(started_at=None), 60) == 60


# ── episode cards in the webhook job ────────────────────────────────────────

_CARD_PAYLOAD = {"media_type": "show", "title": "Andor", "year": 2022, "season_number": 2, "tvdb_id": 393189,
                 "imported_episodes": [[2, 5]]}


def _card(season, episode):
    return {"asset_type": "episode", "season_number": season, "episode_number": episode,
            "path": f"/tmp/Andor (2022)/S{season:02d}E{episode:02d}.jpg"}


def _card_upload_result(*, posters, artwork):
    stats = dict(_single_upload_result(uploaded=0)["stats"], scanned=posters, matched=posters, already_current=posters)
    return {"success": True, "stats": {**stats, "artwork": {"scanned": 0, "matched": 0, "uploaded": 0, "uploaded_files": 0,
                                                             "already_current": 0, "awaiting_plex": 0, "errors": 0, "by_type": {}, **artwork}}}


class _CardFakeService(_PendingServerFakeService):
    _cards_of_season = staticmethod(AssetUploadService._cards_of_season)
    cards: list = []
    sent: set = set()

    def _get_local_cards(self, _destination):
        return list(self.cards)

    def cards_awaiting_scan(self, episodes, **_target):
        """One server: an episode is scanned in once its card has gone up."""
        wanted = {(int(season), int(number)) for season, number in episodes}
        return {
            f"S{c['season_number']:02d}E{c['episode_number']:02d}": ["Plex 'plexy'"]
            for c in self.cards if (c["season_number"], c["episode_number"]) in wanted and c["path"] not in self.sent
        }


def _cards_switch(test_db, on=True):
    test_db.add(Setting(key="plex_webhook_cards", value="true" if on else "false"))
    test_db.commit()


def test_sonarr_payload_keeps_the_imported_episode_numbers():
    import modules.upload as upload_module

    parsed = upload_module._parse_arr_webhook_payload({
        "eventType": "Download", "series": {"title": "Andor", "year": 2022, "tvdbId": 393189},
        "episodes": [{"seasonNumber": 2, "episodeNumber": 5}, {"seasonNumber": 2, "episodeNumber": 6}, {"episodeNumber": 7}],
    })
    assert parsed["season_number"] == 2 and parsed["imported_episodes"] == [[2, 5], [2, 6]]


def test_webhook_sends_the_cards_of_a_show_that_has_no_poster(test_db, monkeypatch):
    import modules.upload as upload_module

    _cards_switch(test_db)
    job_id = _queue_webhook_job(test_db, monkeypatch)
    cards = [_card(2, 5), _card(2, 6)]

    class _Fake(_CardFakeService):
        def _get_local_assets(self, _destination):
            return []

        def run_single_upload(self, **kwargs):
            assert kwargs["include_cards"] is True
            _Fake.sent = {c["path"] for c in cards}
            return _card_upload_result(posters=0, artwork={"scanned": 2, "matched": 2, "uploaded": 2, "uploaded_files": 2, "by_type": {"card": 2}})

    _Fake.cards, _Fake.sent = cards, set()
    monkeypatch.setattr("modules.upload.AssetUploadService", _Fake)

    upload_module.run_plex_webhook_background_job(job_id, dict(_CARD_PAYLOAD), False, False, 3, 1)

    refreshed = test_db.query(Job).filter(Job.id == job_id).first()
    assert refreshed.status == "completed"
    assert refreshed.message.startswith("Webhook upload complete")
    assert "artwork 2 file(s): 2 uploaded" in refreshed.message


def _capture_notifications(monkeypatch):
    sent: list = []
    monkeypatch.setattr("modules.upload.send_notification", lambda _db, **kwargs: sent.append(kwargs))
    return sent


def test_webhook_notifies_when_only_episode_cards_went_up(test_db, monkeypatch):
    import modules.upload as upload_module

    _cards_switch(test_db)
    job_id = _queue_webhook_job(test_db, monkeypatch)
    sent = _capture_notifications(monkeypatch)
    card = _card(2, 5)

    class _Fake(_CardFakeService):
        def run_single_upload(self, **_kwargs):
            _Fake.sent = {card["path"]}
            return _card_upload_result(posters=1, artwork={"scanned": 1, "matched": 1, "uploaded": 1, "uploaded_files": 1, "by_type": {"card": 1}})

    _Fake.cards, _Fake.sent = [card], set()
    monkeypatch.setattr("modules.upload.AssetUploadService", _Fake)

    upload_module.run_plex_webhook_background_job(job_id, dict(_CARD_PAYLOAD), False, False, 3, 1)

    assert [n["event_type"] for n in sent] == ["success"]
    assert sent[0]["description"] == "Uploaded episode cards: Andor Season 02"
    fields = {f["name"]: f["value"] for f in sent[0]["fields"]}
    assert fields["Uploaded"] == "1 episode card" and fields["Episode cards"] == "1"


def test_webhook_notification_counts_a_poster_sent_to_two_servers_once(test_db, monkeypatch):
    import modules.upload as upload_module

    job_id = _queue_webhook_job(test_db, monkeypatch)
    sent = _capture_notifications(monkeypatch)

    class _Fake(_PendingServerFakeService):
        def run_single_upload(self, **_kwargs):
            result = _single_upload_result(uploaded=1)
            result["stats"]["uploaded"] = 2   # the one file went to two servers
            return result

    monkeypatch.setattr("modules.upload.AssetUploadService", _Fake)

    upload_module.run_plex_webhook_background_job(job_id, dict(_PENDING_PAYLOAD), False, False, 3, 1)

    assert [n["event_type"] for n in sent] == ["success"]
    assert {f["name"]: f["value"] for f in sent[0]["fields"]}["Uploaded"] == "1"


def test_webhook_stays_quiet_when_only_other_artwork_went_up(test_db, monkeypatch):
    import modules.upload as upload_module

    _cards_switch(test_db)
    job_id = _queue_webhook_job(test_db, monkeypatch)
    sent = _capture_notifications(monkeypatch)

    class _Fake(_CardFakeService):
        def run_single_upload(self, **_kwargs):
            return _card_upload_result(posters=1, artwork={"scanned": 1, "matched": 1, "uploaded": 1, "uploaded_files": 1, "by_type": {"logo": 1}})

    _Fake.cards, _Fake.sent = [], set()
    monkeypatch.setattr("modules.upload.AssetUploadService", _Fake)

    upload_module.run_plex_webhook_background_job(job_id, dict(_CARD_PAYLOAD), False, False, 3, 1)

    assert sent == []
    assert test_db.query(Job).filter(Job.id == job_id).first().message.startswith("Webhook upload complete")


def test_webhook_still_skips_a_show_with_no_poster_while_card_uploads_are_off(test_db, monkeypatch):
    import modules.upload as upload_module

    _cards_switch(test_db, on=False)
    job_id = _queue_webhook_job(test_db, monkeypatch)

    class _Fake(_CardFakeService):
        def _get_local_assets(self, _destination):
            return []

        def run_single_upload(self, **_kwargs):
            raise AssertionError("nothing to upload")

    _Fake.cards, _Fake.sent = [_card(2, 5)], set()
    monkeypatch.setattr("modules.upload.AssetUploadService", _Fake)

    upload_module.run_plex_webhook_background_job(job_id, dict(_CARD_PAYLOAD), False, False, 3, 1)

    refreshed = test_db.query(Job).filter(Job.id == job_id).first()
    assert refreshed.status == "completed" and refreshed.message.startswith("Webhook skipped (no local assets)")


def test_webhook_waits_for_the_imported_episode_and_then_sends_its_card(test_db, monkeypatch):
    """Sonarr reports the import before the server scans the episode: the posters are current
    and the card reads as cached, yet the job must wait and send the card."""
    import modules.upload as upload_module

    _cards_switch(test_db)
    job_id = _queue_webhook_job(test_db, monkeypatch)
    run_calls: list = []
    card = _card(2, 5)

    class _Fake(_CardFakeService):
        def is_single_target_fully_cached(self, **_kwargs):
            return True

        def is_series_show_poster_cached(self, **_kwargs):
            return True

        def run_single_upload(self, **_kwargs):
            run_calls.append(1)
            if len(run_calls) < 3:
                return _card_upload_result(posters=1, artwork={"scanned": 2, "matched": 2, "already_current": 1, "awaiting_plex": 1})
            _Fake.sent = {card["path"]}
            return _card_upload_result(posters=1, artwork={"scanned": 2, "matched": 2, "uploaded": 1, "uploaded_files": 1,
                                                           "already_current": 1, "by_type": {"card": 1}})

    _Fake.cards, _Fake.sent = [card, _card(2, 4)], {_card(2, 4)["path"]}
    monkeypatch.setattr("modules.upload.AssetUploadService", _Fake)

    upload_module.run_plex_webhook_background_job(job_id, dict(_CARD_PAYLOAD), False, False, 5, 1)

    refreshed = test_db.query(Job).filter(Job.id == job_id).first()
    assert refreshed.status == "completed"
    assert len(run_calls) == 3
    assert refreshed.message.startswith("Webhook upload complete")
    assert "artwork 2 file(s): 1 uploaded, 1 already current" in refreshed.message


def test_card_wait_names_the_servers_and_the_episodes():
    import modules.upload as upload_module

    assert upload_module._cards_waiting_text({"S02E05": ["Jellyfin 'main'"]}) == "Jellyfin 'main' has not scanned S02E05 yet"
    assert upload_module._cards_waiting_text({"S02E06": ["Plex 'a'"], "S02E05": ["Jellyfin 'b'", "Plex 'a'"]}) == (
        "Jellyfin 'b' and Plex 'a' have not scanned S02E05, S02E06 yet"
    )


def test_webhook_stops_waiting_for_an_episode_that_never_arrives(test_db, monkeypatch):
    import modules.upload as upload_module

    _cards_switch(test_db)
    job_id = _queue_webhook_job(test_db, monkeypatch)
    run_calls: list = []

    class _Fake(_CardFakeService):
        def run_single_upload(self, **_kwargs):
            run_calls.append(1)
            return _card_upload_result(posters=1, artwork={"scanned": 1, "matched": 1, "awaiting_plex": 1})

    _Fake.cards, _Fake.sent = [_card(2, 5)], set()
    monkeypatch.setattr("modules.upload.AssetUploadService", _Fake)

    upload_module.run_plex_webhook_background_job(job_id, dict(_CARD_PAYLOAD), False, False, 3, 1)

    refreshed = test_db.query(Job).filter(Job.id == job_id).first()
    assert refreshed.status == "completed"
    assert len(run_calls) == 3
    assert "1 waiting for an episode" in refreshed.message


def test_webhook_does_not_wait_for_cards_of_episodes_the_import_did_not_name(test_db, monkeypatch):
    """A drive can hold cards for episodes that are not downloaded: only the imported one is waited for."""
    import modules.upload as upload_module

    _cards_switch(test_db)
    job_id = _queue_webhook_job(test_db, monkeypatch)
    run_calls: list = []

    class _Fake(_CardFakeService):
        def run_single_upload(self, **_kwargs):
            run_calls.append(1)
            return _card_upload_result(posters=1, artwork={"scanned": 2, "matched": 2, "already_current": 1, "awaiting_plex": 1})

    _Fake.cards, _Fake.sent = [_card(2, 5), _card(2, 9)], {_card(2, 5)["path"]}
    monkeypatch.setattr("modules.upload.AssetUploadService", _Fake)

    upload_module.run_plex_webhook_background_job(job_id, dict(_CARD_PAYLOAD), False, False, 3, 1)

    assert test_db.query(Job).filter(Job.id == job_id).first().status == "completed"
    assert len(run_calls) == 1


# ── logo, background and square art of a title with no poster ───────────────

_LOGO = {"asset_type": "logo", "path": "/tmp/Verity (2026)/logo.png"}


def _artwork_switch(test_db, on=True):
    test_db.add(Setting(key="plex_webhook_artwork", value="true" if on else "false"))
    test_db.commit()


class _ArtworkOnlyFakeService(_PendingServerFakeService):
    placed: list = []
    rename_calls: list = []
    upload_calls: list = []

    def _get_local_assets(self, _destination):
        return []

    def _get_local_artwork(self, _destination):
        return list(self.placed)

    def run_single_upload(self, **kwargs):
        self.upload_calls.append(kwargs["include_artwork"])
        return _card_upload_result(posters=0, artwork={"scanned": 1, "matched": 1, "uploaded": 1, "uploaded_files": 1, "by_type": {"logo": 1}})


def _run_artwork_only_job(test_db, monkeypatch, *, placed, rename_places=None):
    import modules.upload as upload_module

    job_id = _queue_webhook_job(test_db, monkeypatch)
    fake = _ArtworkOnlyFakeService
    fake.placed, fake.rename_calls, fake.upload_calls = list(placed), [], []
    monkeypatch.setattr("modules.upload.AssetUploadService", fake)

    def _fake_rename(_db, _job, _payload, dry_run=False, **kwargs):
        fake.rename_calls.append(kwargs["artwork"])
        fake.placed.extend(rename_places)
        return {"rename": {"attempted": True, "success": True, "matched": len(rename_places)}, "border": {"enabled": False}}

    monkeypatch.setattr("modules.upload._run_webhook_preupload_rename_pass", _fake_rename)
    upload_module.run_plex_webhook_background_job(job_id, dict(_PENDING_PAYLOAD), False, rename_places is not None, 3, 1)
    return test_db.query(Job).filter(Job.id == job_id).first()


def test_webhook_sends_the_placed_artwork_of_a_title_that_has_no_poster(test_db, monkeypatch):
    _artwork_switch(test_db)

    job = _run_artwork_only_job(test_db, monkeypatch, placed=[_LOGO])

    assert _ArtworkOnlyFakeService.upload_calls == [True]
    assert job.status == "completed" and job.message.startswith("Webhook upload complete")
    assert "artwork 1 file(s): 1 uploaded" in job.message and "no local poster for movie" in job.message


def test_webhook_sends_the_artwork_its_rename_placed_for_a_title_that_has_no_poster(test_db, monkeypatch):
    _artwork_switch(test_db)

    job = _run_artwork_only_job(test_db, monkeypatch, placed=[], rename_places=[_LOGO])

    assert _ArtworkOnlyFakeService.rename_calls == [True] and _ArtworkOnlyFakeService.upload_calls == [True]
    assert job.status == "completed" and job.message.startswith("Webhook upload complete")


def test_webhook_still_skips_a_title_with_no_poster_and_no_artwork_after_its_rename(test_db, monkeypatch):
    _artwork_switch(test_db)

    job = _run_artwork_only_job(test_db, monkeypatch, placed=[], rename_places=[])

    assert _ArtworkOnlyFakeService.upload_calls == []
    assert job.status == "completed" and job.message.startswith("Webhook skipped (no local assets)")
    assert "Your drives have no poster for" in job.message


def test_webhook_still_skips_a_title_with_no_poster_while_artwork_uploads_are_off(test_db, monkeypatch):
    _artwork_switch(test_db, on=False)

    job = _run_artwork_only_job(test_db, monkeypatch, placed=[_LOGO], rename_places=[])

    assert _ArtworkOnlyFakeService.rename_calls == [False] and _ArtworkOnlyFakeService.upload_calls == []
    assert job.status == "completed" and job.message.startswith("Webhook skipped (no local assets)")


# ── what a webhook's title has no Posterflow file for: badged on the image the server has ──

class _BadgingFakeService(_PendingServerFakeService):
    """Overlays is set to badge the servers' own images; `outcomes` are what each look finds."""
    outcomes: list = []
    looks: list = []
    searches: list = []
    uploads: list = []
    wants = True

    def prepare_webhook_context(self, **kwargs):
        self.searches.append(kwargs.get("only_instances"))
        return None

    def badges_the_rest(self):
        return self.wants

    def badge_target_server_images(self, **target):
        self.looks.append(target)
        return {"posters": 0, "cards": 0, "failed": 0, "waiting": {}, **self.outcomes[min(len(self.looks), len(self.outcomes)) - 1]}

    def webhook_pending_servers(self):
        return []

    def run_single_upload(self, **_kwargs):
        self.uploads.append(1)
        return _single_upload_result(uploaded=1)


def _run_badging_job(test_db, monkeypatch, payload, outcomes, *, attempts=3, **members):
    import modules.upload as upload_module

    job_id = _queue_webhook_job(test_db, monkeypatch)
    sent = _capture_notifications(monkeypatch)
    fake = type("_Fake", (_BadgingFakeService,), {"outcomes": outcomes, "looks": [], "searches": [], "uploads": [], **members})
    monkeypatch.setattr("modules.upload.AssetUploadService", fake)
    upload_module.run_plex_webhook_background_job(job_id, dict(payload), False, False, attempts, 1)
    return test_db.query(Job).filter(Job.id == job_id).first(), fake, sent


def test_webhook_badges_the_servers_own_card_of_a_new_episode_when_its_posters_are_already_up(test_db, monkeypatch):
    """A new episode of a season whose posters went up long ago, and no drive has a card for it:
    the job used to end at "already uploaded"; now the episode's own card gets its badge first."""
    job, fake, sent = _run_badging_job(test_db, monkeypatch, _CARD_PAYLOAD, [{"cards": 1}],
                                       is_single_target_fully_cached=lambda self, **_kw: True, is_series_show_poster_cached=lambda self, **_kw: True)
    assert job.status == "completed" and fake.uploads == []
    assert job.message == "Webhook skipped (already uploaded) complete: Andor already uploaded for matched libraries; badged 1 episode card on the image the server has"
    assert len(fake.looks) == 1
    look = fake.looks[0]
    assert (look["media_type"], look["title"], look["year"], look["season_number"], look["tvdb_id"]) == ("show", "Andor", 2022, 2, 393189)
    assert look["imported_episodes"] == [[2, 5]]
    assert sent == []  # badging the server's own image is not news


def test_webhook_waits_for_the_imported_episode_before_badging_its_own_card(test_db, monkeypatch):
    waiting = {"waiting": {"S02E05": ["Plex 'plexy'"]}}
    job, fake, _sent = _run_badging_job(test_db, monkeypatch, _CARD_PAYLOAD, [waiting, waiting, {"cards": 1}],
                                        is_single_target_fully_cached=lambda self, **_kw: True, is_series_show_poster_cached=lambda self, **_kw: True)
    assert len(fake.looks) == 3 and job.status == "completed" and "badged 1 episode card" in job.message
    assert fake.searches == [None] * 4  # the job's own search, then every server again before each look


def test_webhook_stops_waiting_to_badge_an_episode_that_never_arrives(test_db, monkeypatch):
    waiting = {"waiting": {"S02E05": ["Plex 'plexy'"]}}
    job, fake, _sent = _run_badging_job(test_db, monkeypatch, _CARD_PAYLOAD, [waiting],
                                        is_single_target_fully_cached=lambda self, **_kw: True, is_series_show_poster_cached=lambda self, **_kw: True)
    assert len(fake.looks) == 3 and job.status == "completed"
    assert job.message == "Webhook skipped (already uploaded) complete: Andor already uploaded for matched libraries"


def test_webhook_badges_the_servers_own_poster_of_a_title_no_drive_has_a_poster_for(test_db, monkeypatch):
    job, fake, sent = _run_badging_job(test_db, monkeypatch, _PENDING_PAYLOAD, [{"posters": 1}], _get_local_assets=lambda self, _destination: [])
    assert job.status == "completed" and fake.uploads == [] and len(fake.looks) == 1
    assert job.message.startswith("Webhook skipped (no local assets) complete: ") and job.message.endswith(" Badged 1 poster on the image the server has.")
    assert fake.looks[0]["media_type"] == "movie" and fake.looks[0]["imported_episodes"] == []
    # The "no poster" notice goes out as before and says nothing of the badge.
    assert [n["title"] for n in sent] == ["Asset Upload Skipped"] and "adged" not in sent[0]["description"]


def test_webhook_waits_for_a_server_to_have_a_title_with_no_poster_before_badging_it(test_db, monkeypatch):
    def still_pending(self):
        return ["Jellyfin 'jelly'"] if len(self.looks) < 2 else []

    job, fake, _sent = _run_badging_job(test_db, monkeypatch, _PENDING_PAYLOAD, [{"posters": 1}, {"posters": 1}],
                                        _get_local_assets=lambda self, _destination: [], webhook_pending_servers=still_pending)
    assert len(fake.looks) == 2 and "Badged 2 posters on the image the server has." in job.message


def test_webhook_badges_what_is_left_after_its_uploads_without_waiting_for_servers_again(test_db, monkeypatch):
    """The uploads have waited out their attempts for a server that never scanned the title: the
    badging that follows looks once and does not wait for that server a second time."""
    job, fake, sent = _run_badging_job(test_db, monkeypatch, _PENDING_PAYLOAD, [{"posters": 1, "cards": 2}], attempts=2,
                                       webhook_pending_servers=lambda self: ["Jellyfin 'jelly'"])
    assert job.status == "completed" and len(fake.uploads) == 2 and len(fake.looks) == 1
    assert job.message.startswith("Webhook upload complete: ") and job.message.endswith("; badged 1 poster and 2 episode cards on the image the server has")
    assert [n["title"] for n in sent] == ["Asset Upload"]  # the upload's own notice, as before


def test_webhook_leaves_the_servers_own_images_alone_when_overlays_do_not_badge_them(test_db, monkeypatch):
    job, fake, _sent = _run_badging_job(test_db, monkeypatch, _CARD_PAYLOAD, [{"cards": 1}], wants=False,
                                        is_single_target_fully_cached=lambda self, **_kw: True, is_series_show_poster_cached=lambda self, **_kw: True)
    assert job.status == "completed" and fake.looks == [] and fake.searches == [None]
    assert job.message == "Webhook skipped (already uploaded) complete: Andor already uploaded for matched libraries"


def test_a_failed_look_at_the_servers_own_images_never_fails_the_webhook(test_db, monkeypatch):
    def broken(self, **_target):
        raise RuntimeError("the server went away")

    job, _fake, _sent = _run_badging_job(test_db, monkeypatch, _CARD_PAYLOAD, [{}], badge_target_server_images=broken,
                                         is_single_target_fully_cached=lambda self, **_kw: True, is_series_show_poster_cached=lambda self, **_kw: True)
    assert job.status == "completed" and job.message == "Webhook skipped (already uploaded) complete: Andor already uploaded for matched libraries"


_SINGLE_PAYLOAD = {"media_type": "show", "title": "Andor", "year": 2022, "tvdb_id": 393189, "season_number": 2}


def _run_single_badging_job(test_db, monkeypatch, payload, outcomes, **members):
    import modules.upload as upload_module

    job_id = _queue_webhook_job(test_db, monkeypatch)
    monkeypatch.setattr("modules.upload._run_webhook_preupload_rename_pass", lambda *args, **kwargs: {})
    fake = type("_Fake", (_BadgingFakeService,), {"outcomes": outcomes, "looks": [], "searches": [], "uploads": [], **members})
    monkeypatch.setattr("modules.upload.AssetUploadService", fake)
    upload_module.run_plex_single_manual_background_job(job_id, dict(payload))
    return test_db.query(Job).filter(Job.id == job_id).first(), fake


def test_a_single_upload_badges_what_its_title_has_no_file_for(test_db, monkeypatch):
    """As a webhook does for its title, on the search the upload itself made."""
    job, fake = _run_single_badging_job(test_db, monkeypatch, _SINGLE_PAYLOAD, [{"posters": 1, "cards": 2}])
    assert job.status == "completed" and fake.uploads == [1]
    assert job.message.startswith("Manual single upload complete: Andor — ")
    assert job.message.endswith("; badged 1 poster and 2 episode cards on the image the server has")
    assert fake.searches == [None] and len(fake.looks) == 1  # no second search
    look = fake.looks[0]
    assert (look["media_type"], look["title"], look["year"], look["season_number"], look["tvdb_id"]) == ("show", "Andor", 2022, 2, 393189)
    assert look["imported_episodes"] == [] and look["episodes_only"] is False and look["dry_run"] is False


def test_a_single_upload_with_no_files_of_its_own_still_badges_the_title(test_db, monkeypatch):
    def nothing_local(self, **_kwargs):
        return {"success": True, "message": "No local assets found for 'Andor'.", "stats": {}}

    job, fake = _run_single_badging_job(test_db, monkeypatch, _SINGLE_PAYLOAD, [{"posters": 1}], run_single_upload=nothing_local)
    assert job.status == "completed" and len(fake.looks) == 1
    assert job.message.endswith("; badged 1 poster on the image the server has")


def test_a_single_dry_run_says_what_it_would_badge(test_db, monkeypatch):
    job, fake = _run_single_badging_job(test_db, monkeypatch, dict(_SINGLE_PAYLOAD, dry_run=True), [{"cards": 3}])
    assert job.status == "completed" and fake.looks[0]["dry_run"] is True
    assert job.message.endswith("; would badge 3 episode cards on the image the server has")


def test_a_single_upload_leaves_the_servers_own_images_alone_when_overlays_do_not_badge_them(test_db, monkeypatch):
    job, fake = _run_single_badging_job(test_db, monkeypatch, _SINGLE_PAYLOAD, [{"posters": 1}], wants=False)
    assert job.status == "completed" and fake.looks == [] and "badge" not in job.message


def test_a_failed_look_at_the_servers_own_images_never_fails_a_single_upload(test_db, monkeypatch):
    def broken(self, **_target):
        raise RuntimeError("the server went away")

    job, _fake = _run_single_badging_job(test_db, monkeypatch, _SINGLE_PAYLOAD, [{}], badge_target_server_images=broken)
    assert job.status == "completed" and "badge" not in job.message


class _TitleHook:
    """Enough of the overlay engine for a webhook's title: it notes the items it is handed."""

    def __init__(self, *, seasons=True, tracked=()):
        self.seasons, self.tracked, self.handed, self.dry_runs = seasons, set(tracked), [], []

    def badges_server_images(self):
        return True

    def badges_seasons(self):
        return self.seasons

    def wants_server_cards(self, show):
        return show.client.instance_name != "no-cards"

    def tracks(self, instance_name, item_id):
        return (instance_name, item_id) in self.tracked

    def badge_on_server(self, items, dry_run=False):
        self.dry_runs.append(dry_run)
        self.handed = [(item.client.instance_name, item.item_type, item.item_id, parent.item_id if parent else None) for item, parent in items]
        return {"posters": 1, "cards": len([1 for item, _ in items if item.item_type == "episode"]), "failed": 0}


def _title_server(name, kind, show_id, episodes):
    from types import SimpleNamespace

    from util.media_server.types import MediaServerItem

    client = SimpleNamespace(instance_name=name, server_type=kind, server_id=f"id-{name}")
    show = MediaServerItem(item_id=show_id, item_type="show", title="Andor", year=2022, provider_ids={"tvdb": "393189"},
                           library_key=f"id-{name}:2", client=client)
    seasons = [MediaServerItem(item_id=f"{show_id}s{n}", item_type="season", title=f"Season {n}", index=n, parent_id=show_id, client=client) for n in (1, 2)]
    listed = [MediaServerItem(item_id=f"{show_id}e{s}{e}", item_type="episode", title=f"Episode {e}", index=e, season_index=s, show_id=show_id, client=client)
              for s, e in episodes]
    client.get_seasons = lambda _show: seasons
    client.get_episodes = lambda _show: listed
    return show


def test_a_dry_look_at_a_title_is_a_dry_look_for_the_engine_too(test_db):
    service = AssetUploadService(test_db)
    plex = _title_server("plexy", "plex", "20", [(2, 4)])
    service._preflight_context_cache = (None, Path("/tmp"), {"movies": {}, "shows": {"id:tvdb:393189": [plex]}, "collections": {}}, [])
    hook = _TitleHook()
    service._overlay_hook = hook
    target = dict(media_type="show", title="Andor", year=2022, tvdb_id=393189)

    service.badge_target_server_images(**target, dry_run=True)
    service.badge_target_server_images(**target)

    assert hook.dry_runs == [True, False]


def test_an_edition_upgrade_leaves_the_titles_other_copies_as_they_are(test_db):
    """Plex keeps a title's editions as separate items. An edition upgrade's files go to that
    edition's copy, so the copy Plex is about to drop, or another edition that is kept, is not
    one "with no Posterflow file": the server's own poster is never badged over it."""
    from types import SimpleNamespace

    from util.media_server.types import CAP_EDITIONS, MediaServerItem

    def copy(name, item_id, edition=None, editions=True):
        client = SimpleNamespace(instance_name=name, server_type="plex" if editions else "tofa", server_id=f"id-{name}",
                                 supports=lambda capability: editions and capability == CAP_EDITIONS)
        return MediaServerItem(item_id=item_id, item_type="movie", title="Aliens", year=1986, provider_ids={"tmdb": "679"},
                               library_key=f"id-{name}:1", edition_title=edition, client=client)

    service = AssetUploadService(test_db)
    copies = [copy("plexy", "100"), copy("plexy", "150", "Theatrical"), copy("plexy", "200", "Extended Cut"), copy("tofa", "t1", editions=False)]
    service._preflight_context_cache = (None, Path("/tmp"), {"movies": {"id:tmdb:679": copies}, "shows": {}, "collections": {}}, [])
    hook = _TitleHook()
    service._overlay_hook = hook
    target = dict(media_type="movie", title="Aliens", year=1986, tmdb_id=679)

    service.badge_target_server_images(**target)
    assert sorted(item_id for _name, _kind, item_id, _parent in hook.handed) == ["100", "150", "200", "t1"]  # no upgrade: every copy
    service.set_expected_edition("Extended Cut")
    service.badge_target_server_images(**target)
    assert sorted(item_id for _name, _kind, item_id, _parent in hook.handed) == ["200", "t1"]
    service.set_expected_edition(AssetUploadService.DEFAULT_EDITION_MOVIE)  # the edition was taken off the file
    service.badge_target_server_images(**target)
    assert sorted(item_id for _name, _kind, item_id, _parent in hook.handed) == ["100", "t1"]


def test_a_pass_says_every_image_it_sent():
    from modules.upload import _uploaded_text

    assert _uploaded_text(1, 0) == "1 poster uploaded" and _uploaded_text(3, 0) == "3 posters uploaded"
    assert _uploaded_text(1, 3) == "1 poster and 3 artwork images uploaded" and _uploaded_text(0, 1) == "1 artwork image uploaded"


def test_a_webhooks_title_hands_the_engine_what_it_has_no_file_for(test_db):
    """The show's poster, the imported season's poster, and that season's episodes that carry no
    badge yet or were just imported, on every server the search found the show on."""
    service = AssetUploadService(test_db)
    plex = _title_server("plexy", "plex", "20", [(1, 1), (2, 4), (2, 5)])
    jelly = _title_server("jelly", "jellyfin", "j20", [(2, 4)])          # has not scanned the new episode in
    service._preflight_context_cache = (None, Path("/tmp"), {"movies": {}, "shows": {"id:tvdb:393189": [plex, jelly]}, "collections": {}}, [])
    hook = _TitleHook(tracked={("plexy", "20e24")})                       # S02E04 on Plex already carries its badge
    service._overlay_hook = hook
    target = dict(media_type="show", title="Andor", year=2022, tvdb_id=393189)

    outcome = service.badge_target_server_images(**target, season_number=2, imported_episodes=[[2, 5]])
    assert hook.handed == [
        ("plexy", "show", "20", None), ("jelly", "show", "j20", None),
        ("plexy", "season", "20s2", "20"), ("plexy", "episode", "20e25", "20"),
        ("jelly", "season", "j20s2", "j20"), ("jelly", "episode", "j20e24", "j20"),
    ]
    assert outcome == {"posters": 1, "cards": 2, "failed": 0, "waiting": {"S02E05": ["Jellyfin 'jelly'"]}}

    # An upgrade's episode is looked at again though it carries a badge; no season named means every season.
    hook.tracked = {("plexy", "20e24"), ("plexy", "20e25"), ("plexy", "20e11")}
    service.badge_target_server_images(**target, imported_episodes=[[2, 5]])
    assert [row[2] for row in hook.handed if row[0] == "plexy"] == ["20", "20s1", "20s2", "20e25"]

    # Season posters not badged, and a library no card overlay covers: only the show's poster is handed over.
    hook.seasons = False
    plex.client.instance_name = jelly.client.instance_name = "no-cards"
    assert service.badge_target_server_images(**target, season_number=2, imported_episodes=[[2, 5]])["waiting"] == {}
    assert [row[1] for row in hook.handed] == ["show", "show"]


def test_a_webhooks_title_is_left_alone_without_a_search_or_the_option(test_db):
    service = AssetUploadService(test_db)
    hook = _TitleHook()
    service._overlay_hook = hook
    nothing = {"posters": 0, "cards": 0, "failed": 0, "waiting": {}}
    assert service.badge_target_server_images(media_type="movie", title="Verity", year=2026, tmdb_id=1) == nothing and hook.handed == []  # no full index is built for it
    movie = _title_server("plexy", "plex", "7", [])
    movie.item_type = "movie"
    service._preflight_context_cache = (None, Path("/tmp"), {"movies": {"id:tmdb:1": [movie]}, "shows": {}, "collections": {}}, [])
    hook.badges_server_images = lambda: False
    assert service.badge_target_server_images(media_type="movie", title="Verity", year=2026, tmdb_id=1) == nothing and hook.handed == []
    hook.badges_server_images = lambda: True
    assert service.badge_target_server_images(media_type="movie", title="Verity", year=2026, tmdb_id=1)["posters"] == 1
    assert hook.handed == [("plexy", "movie", "7", None)]
