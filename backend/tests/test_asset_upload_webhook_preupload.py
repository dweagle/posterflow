"""Webhook preupload rename pass: targeted scope, border tmp, fast path, adopt-existing."""

import json
from pathlib import Path
from datetime import datetime, timezone

import pytest

from models.setting import Setting
from models.drive import Drive
from models.job import Job
from models.poster import Poster


def test_webhook_preupload_rename_pass_uses_targeted_scope(test_db, monkeypatch):
    """Webhook rename-then-upload prepass should pass single-item target filters to rename service."""
    import modules.upload as asset_upload_module

    captured_kwargs = {}

    class _FakeAssetRenamerService:
        def __init__(self, _db, **_kwargs):
            pass

        def rename_posters(self, **kwargs):
            captured_kwargs.update(kwargs)
            return {
                "success": True,
                "stats": {"total_matched": 1, "movies": 1, "shows": 0, "collections": 0},
            }

    monkeypatch.setattr("modules.upload.AssetRenamerService", _FakeAssetRenamerService)

    test_db.add(Setting(key="poster_destination", value="/tmp/organized"))
    test_db.add(Setting(key="poster_drive_priority", value=json.dumps({"drive_ids": [1]})))
    test_db.add(
        Drive(
            id=1,
            name="MM2K Movies",
            drive_id="drive-1",
            style_type="MM2K",
            subscribed=True,
        )
    )
    job = Job(job_type="asset_upload_webhook", status="pending", progress=0, message="Queued")
    test_db.add(job)
    test_db.commit()

    parsed_payload = {
        "media_type": "movie",
        "title": "The Matrix",
        "year": 1999,
        "tmdb_id": 603,
        "imdb_id": "tt0133093",
        "tvdb_id": None,
        "season_number": None,
    }

    asset_upload_module._run_webhook_preupload_rename_pass(test_db, job, parsed_payload)

    assert captured_kwargs["target_media_type"] == "movie"
    assert captured_kwargs["target_title"] == "The Matrix"
    assert captured_kwargs["target_year"] == 1999
    assert captured_kwargs["target_tmdb_id"] == 603
    assert captured_kwargs["target_imdb_id"] == "tt0133093"
    assert captured_kwargs["destination_dir"] == "/tmp/organized"
    assert captured_kwargs["use_temp_folder"] is True


def test_webhook_preupload_rename_pass_runs_border_with_tmp_when_enabled(test_db, monkeypatch):
    """Webhook preupload rename pass should run standard border pass from destination/tmp when auto_run_border is enabled."""
    import modules.upload as asset_upload_module

    captured_border_kwargs = {}

    class _FakeAssetUploadService:
        def set_arr_instance_scope(self, _arr_instance=None):
            pass

        def __init__(self, _db, **_kwargs):
            pass

        def _discover_local_assets(self, _destination):
            return []

    class _FakeAssetRenamerService:
        def __init__(self, _db, **_kwargs):
            pass

        def rename_posters(self, **_kwargs):
            return {
                "success": True,
                "stats": {"total_matched": 1, "movies": 1, "shows": 0, "collections": 0},
            }

    class _FakeBorderReplacerService:
        def __init__(self, _db, **_kwargs):
            pass

        def process_posters(self, **kwargs):
            captured_border_kwargs.update(kwargs)
            return {"success": True, "changed": 1, "skipped": 0}

    monkeypatch.setattr("modules.upload.AssetUploadService", _FakeAssetUploadService)
    monkeypatch.setattr("modules.upload.AssetRenamerService", _FakeAssetRenamerService)
    monkeypatch.setattr("modules.upload.BorderReplacerService", _FakeBorderReplacerService)
    monkeypatch.setattr(
        "modules.upload.os.path.exists",
        lambda path: str(path).endswith("/tmp"),
    )

    test_db.add(Setting(key="poster_destination", value="/tmp/organized"))
    test_db.add(Setting(key="poster_drive_priority", value=json.dumps({"drive_ids": [1]})))
    test_db.add(Setting(key="auto_run_border", value="true"))
    test_db.add(
        Drive(
            id=1,
            name="MM2K Movies",
            drive_id="drive-1",
            style_type="MM2K",
            subscribed=True,
        )
    )

    job = Job(job_type="asset_upload_webhook", status="pending", progress=0, message="Queued")
    test_db.add(job)
    test_db.commit()

    parsed_payload = {
        "media_type": "movie",
        "title": "The Matrix",
        "year": 1999,
        "tmdb_id": 603,
        "imdb_id": "tt0133093",
        "tvdb_id": None,
        "season_number": None,
    }

    asset_upload_module._run_webhook_preupload_rename_pass(test_db, job, parsed_payload)

    assert captured_border_kwargs["source_dir"] == "/tmp/organized/tmp"
    assert captured_border_kwargs["destination_dir"] == "/tmp/organized"
    assert captured_border_kwargs["dry_run"] is False


def test_webhook_preupload_rename_pass_always_runs_even_when_target_exists_in_destination(test_db, monkeypatch):
    """Webhook preupload rename should still run targeted rename even if destination already has matching assets."""
    import modules.upload as asset_upload_module

    rename_called = {"value": False}

    class _FakeAssetRenamerService:
        def __init__(self, _db, **_kwargs):
            pass

        def rename_posters(self, **kwargs):
            rename_called["value"] = True
            return {
                "success": True,
                "stats": {"total_matched": 1, "movies": 1, "shows": 0, "collections": 0},
            }

    monkeypatch.setattr("modules.upload.AssetRenamerService", _FakeAssetRenamerService)

    test_db.add(Setting(key="poster_destination", value="/tmp/organized"))
    test_db.add(Setting(key="poster_drive_priority", value=json.dumps({"drive_ids": [1]})))
    test_db.add(
        Drive(
            id=1,
            name="MM2K Movies",
            drive_id="drive-1",
            style_type="MM2K",
            subscribed=True,
        )
    )
    job = Job(job_type="asset_upload_webhook", status="pending", progress=0, message="Queued")
    test_db.add(job)
    test_db.commit()

    parsed_payload = {
        "media_type": "movie",
        "title": "The Matrix",
        "year": 1999,
        "tmdb_id": 603,
        "imdb_id": "tt0133093",
        "tvdb_id": None,
        "season_number": None,
    }

    asset_upload_module._run_webhook_preupload_rename_pass(test_db, job, parsed_payload)

    assert rename_called["value"] is True


def test_webhook_preupload_rename_pass_runs_for_title_only_collection_name_overlap(test_db, monkeypatch):
    """Webhook preupload should still execute targeted rename for title overlaps like movie vs collection naming."""
    import modules.upload as asset_upload_module

    rename_called = {"value": False}

    class _FakeAssetRenamerService:
        def __init__(self, _db, **_kwargs):
            pass

        def rename_posters(self, **_kwargs):
            rename_called["value"] = True
            return {
                "success": True,
                "stats": {"total_matched": 1, "movies": 1, "shows": 0, "collections": 0},
            }

    monkeypatch.setattr("modules.upload.AssetRenamerService", _FakeAssetRenamerService)

    test_db.add(Setting(key="poster_destination", value="/tmp/organized"))
    test_db.add(Setting(key="poster_drive_priority", value=json.dumps({"drive_ids": [1]})))
    test_db.add(
        Drive(
            id=1,
            name="MM2K Movies",
            drive_id="drive-1",
            style_type="MM2K",
            subscribed=True,
        )
    )
    job = Job(job_type="asset_upload_webhook", status="pending", progress=0, message="Queued")
    test_db.add(job)
    test_db.commit()

    parsed_payload = {
        "media_type": "movie",
        "title": "Zootopia",
        "year": 2016,
        "tmdb_id": 269149,
        "imdb_id": "tt2948356",
        "tvdb_id": None,
        "season_number": None,
    }

    asset_upload_module._run_webhook_preupload_rename_pass(test_db, job, parsed_payload)

    assert rename_called["value"] is True


def test_webhook_preupload_fast_path_skips_when_exact_target_is_already_current(test_db, monkeypatch):
    """Webhook preupload should skip rename/border only when exact-ID destination asset exists and source is unchanged."""
    import modules.upload as asset_upload_module

    rename_called = {"value": False}
    source_file = "/tmp/source/Zootopia (2016) {tmdb-269149} {imdb-tt2948356}.jpg"

    class _FakeAssetUploadService:
        def set_arr_instance_scope(self, _arr_instance=None):
            pass

        def __init__(self, _db, **_kwargs):
            pass

        def _discover_local_assets(self, _destination):
            return [
                {
                    "asset_type": "main",
                    "season_number": None,
                    "path": "/tmp/organized/Zootopia (2016) {tmdb-269149} {imdb-tt2948356}/poster.jpg",
                }
            ]

    def _fake_rename_posters(self, **_kwargs):
        rename_called["value"] = True
        return {"success": True, "stats": {"total_matched": 1, "movies": 1, "shows": 0, "collections": 0}}

    monkeypatch.setattr("modules.upload.AssetUploadService", _FakeAssetUploadService)
    monkeypatch.setattr("modules.upload.os.path.getmtime", lambda _path: 100.0)
    monkeypatch.setattr("modules.upload.AssetRenamerService.rename_posters", _fake_rename_posters)

    test_db.add(Setting(key="poster_destination", value="/tmp/organized"))
    test_db.add(Setting(key="poster_drive_priority", value=json.dumps({"drive_ids": [1]})))
    test_db.add(
        Drive(
            id=1,
            name="MM2K Movies",
            drive_id="drive-1",
            style_type="MM2K",
            subscribed=True,
        )
    )
    test_db.add(
        Poster(
            drive_id="drive-1",
            file_name="Zootopia.jpg",
            file_path=str(Path(source_file).resolve()),
            file_mtime=100.0,
            last_processed=datetime.fromtimestamp(150, timezone.utc),
        )
    )
    job = Job(job_type="asset_upload_webhook", status="pending", progress=0, message="Queued")
    test_db.add(job)
    test_db.commit()

    parsed_payload = {
        "media_type": "movie",
        "title": "Zootopia",
        "year": 2016,
        "tmdb_id": 269149,
        "imdb_id": "tt2948356",
        "tvdb_id": None,
        "season_number": None,
    }

    asset_upload_module._run_webhook_preupload_rename_pass(test_db, job, parsed_payload)

    assert rename_called["value"] is False


def test_webhook_preupload_reuses_the_placed_poster_scan_of_the_job(test_db, monkeypatch):
    """A webhook job has scanned the placed posters before the rename pass; the pass reads that
    scan instead of walking the folder (and logging its count) a second time."""
    import modules.upload as asset_upload_module

    scans = []
    rename_called = {"value": False}
    source_file = "/tmp/source/Zootopia (2016) {tmdb-269149} {imdb-tt2948356}.jpg"

    class _NoSecondService:
        def __init__(self, _db, **_kwargs):
            raise AssertionError("the rename pass built its own upload service")

    class _JobService:
        def _get_local_assets(self, destination):
            scans.append(str(destination))
            return [
                {
                    "asset_type": "main",
                    "season_number": None,
                    "path": "/tmp/organized/Zootopia (2016) {tmdb-269149} {imdb-tt2948356}/poster.jpg",
                }
            ]

    def _fake_rename_posters(self, **_kwargs):
        rename_called["value"] = True
        return {"success": True, "stats": {"total_matched": 1, "movies": 1, "shows": 0, "collections": 0}}

    monkeypatch.setattr("modules.upload.AssetUploadService", _NoSecondService)
    monkeypatch.setattr("modules.upload.os.path.getmtime", lambda _path: 100.0)
    monkeypatch.setattr("modules.upload.AssetRenamerService.rename_posters", _fake_rename_posters)

    test_db.add(Setting(key="poster_destination", value="/tmp/organized"))
    test_db.add(Setting(key="poster_drive_priority", value=json.dumps({"drive_ids": [1]})))
    test_db.add(Drive(id=1, name="MM2K Movies", drive_id="drive-1", style_type="MM2K", subscribed=True))
    test_db.add(
        Poster(
            drive_id="drive-1",
            file_name="Zootopia.jpg",
            file_path=str(Path(source_file).resolve()),
            file_mtime=100.0,
            last_processed=datetime.fromtimestamp(150, timezone.utc),
        )
    )
    job = Job(job_type="asset_upload_webhook", status="pending", progress=0, message="Queued")
    test_db.add(job)
    test_db.commit()

    parsed_payload = {
        "media_type": "movie",
        "title": "Zootopia",
        "year": 2016,
        "tmdb_id": 269149,
        "imdb_id": "tt2948356",
        "tvdb_id": None,
        "season_number": None,
    }

    asset_upload_module._run_webhook_preupload_rename_pass(test_db, job, parsed_payload, service=_JobService())

    assert scans == ["/tmp/organized"]
    assert rename_called["value"] is False


def test_webhook_preupload_fast_path_runs_when_source_changed_after_last_processed(test_db, monkeypatch):
    """Webhook preupload should run targeted rename when source mtime is newer than last_processed."""
    import modules.upload as asset_upload_module

    rename_called = {"value": False}
    source_file = "/tmp/source/Zootopia (2016) {tmdb-269149} {imdb-tt2948356}.jpg"

    class _FakeAssetUploadService:
        def set_arr_instance_scope(self, _arr_instance=None):
            pass

        def __init__(self, _db, **_kwargs):
            pass

        def _discover_local_assets(self, _destination):
            return [
                {
                    "asset_type": "main",
                    "season_number": None,
                    "path": "/tmp/organized/Zootopia (2016) {tmdb-269149} {imdb-tt2948356}/poster.jpg",
                }
            ]

    def _fake_rename_posters(self, **_kwargs):
        rename_called["value"] = True
        return {"success": True, "stats": {"total_matched": 1, "movies": 1, "shows": 0, "collections": 0}}

    monkeypatch.setattr("modules.upload.AssetUploadService", _FakeAssetUploadService)
    monkeypatch.setattr("modules.upload.os.path.getmtime", lambda _path: 100.0)
    monkeypatch.setattr("modules.upload.AssetRenamerService.rename_posters", _fake_rename_posters)

    test_db.add(Setting(key="poster_destination", value="/tmp/organized"))
    test_db.add(Setting(key="poster_drive_priority", value=json.dumps({"drive_ids": [1]})))
    test_db.add(
        Drive(
            id=1,
            name="MM2K Movies",
            drive_id="drive-1",
            style_type="MM2K",
            subscribed=True,
        )
    )
    test_db.add(
        Poster(
            drive_id="drive-1",
            file_name="Zootopia.jpg",
            file_path=str(Path(source_file).resolve()),
            file_mtime=100.0,
            last_processed=datetime.fromtimestamp(90, timezone.utc),
        )
    )
    job = Job(job_type="asset_upload_webhook", status="pending", progress=0, message="Queued")
    test_db.add(job)
    test_db.commit()

    parsed_payload = {
        "media_type": "movie",
        "title": "Zootopia",
        "year": 2016,
        "tmdb_id": 269149,
        "imdb_id": "tt2948356",
        "tvdb_id": None,
        "season_number": None,
    }

    asset_upload_module._run_webhook_preupload_rename_pass(test_db, job, parsed_payload)

    assert rename_called["value"] is True


def test_webhook_preupload_adopt_existing_skips_when_destination_has_target_asset(test_db, monkeypatch):
    """When adopt-existing mode is enabled, destination title match should skip preupload rename/border prep."""
    import modules.upload as asset_upload_module

    rename_called = {"value": False}

    class _FakeAssetUploadService:
        def set_arr_instance_scope(self, _arr_instance=None):
            pass

        def __init__(self, _db, **_kwargs):
            pass

        def _discover_local_assets(self, _destination):
            return [
                {
                    "asset_type": "main",
                    "season_number": None,
                    "media_key": "zootopia",
                    "path": "/tmp/organized/Zootopia (2016)/poster.jpg",
                }
            ]

    class _FakeAssetRenamerService:
        def __init__(self, _db, **_kwargs):
            pass

        def rename_posters(self, **_kwargs):
            rename_called["value"] = True
            return {"success": True, "stats": {"total_matched": 1, "movies": 1, "shows": 0, "collections": 0}}

    monkeypatch.setattr("modules.upload.AssetUploadService", _FakeAssetUploadService)
    monkeypatch.setattr("modules.upload.AssetRenamerService", _FakeAssetRenamerService)

    test_db.add(Setting(key="poster_destination", value="/tmp/organized"))
    test_db.add(Setting(key="poster_drive_priority", value=json.dumps({"drive_ids": [1]})))
    test_db.add(Setting(key="plex_webhook_adopt_existing_processed", value="true"))
    test_db.add(
        Drive(
            id=1,
            name="MM2K Movies",
            drive_id="drive-1",
            style_type="MM2K",
            subscribed=True,
        )
    )
    job = Job(job_type="asset_upload_webhook", status="pending", progress=0, message="Queued")
    test_db.add(job)
    test_db.commit()

    parsed_payload = {
        "media_type": "movie",
        "title": "Zootopia",
        "year": 2016,
        "tmdb_id": None,
        "imdb_id": None,
        "tvdb_id": None,
        "season_number": None,
    }

    summary = asset_upload_module._run_webhook_preupload_rename_pass(test_db, job, parsed_payload)

    assert rename_called["value"] is False
    assert summary.get("fast_path_skipped") is True


# ── episode cards: placed from the artwork index before the upload ──────────

def _cards_setup(test_db, tmp_path, *, include=("posters", "card")):
    import json as _json
    from models.artwork import Artwork
    from models.artwork_drive import ArtworkDrive
    from models.setting import upsert_setting

    dest = tmp_path / "assets"
    (dest / "Andor (2022) {tvdb-393189}").mkdir(parents=True)
    (dest / "Andor (2022) {tvdb-393189}" / "poster.jpg").write_bytes(b"poster")
    drives = []
    for name, cards in (("first", {"S02E01": b"first-s2e1"}), ("second", {"S01E01": b"second-s1e1", "S02E01": b"second-s2e1", "S02E02": b"second-s2e2"})):
        root = tmp_path / name / "cards"
        root.mkdir(parents=True)
        drive = ArtworkDrive(name=name, drive_id=name, subscribed=True, custom_path=str(tmp_path / name), synced_types="logo,background,squareart,card")
        test_db.add(drive)
        test_db.flush()
        drives.append(drive)
        for key, raw in cards.items():
            path = root / f"Andor (2022) {{tvdb-393189}} - {key}.jpg"
            path.write_bytes(raw)
            test_db.add(Artwork(artwork_drive_id=name, artwork_type="card", file_name=path.name, file_path=str(path), title="Andor", year=2022, tvdb_id=393189))
    upsert_setting(test_db, "artwork_drive_priority", _json.dumps({"drive_ids": [d.id for d in drives]}))
    upsert_setting(test_db, "poster_destination", str(dest))
    upsert_setting(test_db, "asset_renamer_include", _json.dumps(list(include)))
    test_db.commit()
    return dest


def test_indexed_cards_take_each_season_from_one_drive(test_db, tmp_path):
    from services.artwork_scan import indexed_cards_for_show

    _cards_setup(test_db, tmp_path)
    cards = indexed_cards_for_show(test_db, title="Andor", year=2022, tvdb_id=393189)
    assert sorted(cards) == ["S01E01", "S02E01"]                       # season 2 is the first drive's alone
    assert "first" in cards["S02E01"] and "second" in cards["S01E01"]
    assert sorted(indexed_cards_for_show(test_db, title="Andor", year=2022, tvdb_id=393189, season=1)) == ["S01E01"]
    assert indexed_cards_for_show(test_db, title="Other", year=2022, tvdb_id=1) == {}


def _card_override(test_db, **fields):
    from models.poster_override import PosterOverride

    test_db.add(PosterOverride(media_type="show", title="Andor", year=2022, domain="artwork", **fields))
    test_db.commit()


def test_indexed_cards_follow_the_drive_picked_as_the_shows_artwork_set(test_db, tmp_path):
    from services.artwork_scan import indexed_cards_for_show

    _cards_setup(test_db, tmp_path)
    _card_override(test_db, scope="set", drive_id="second")
    cards = indexed_cards_for_show(test_db, title="Andor", year=2022, tvdb_id=393189)
    assert sorted(cards) == ["S01E01", "S02E01", "S02E02"]             # every season the picked drive offers is its own
    assert all("/second/" in path for path in cards.values())


def test_indexed_cards_take_a_pinned_card_over_the_seasons_drive(test_db, tmp_path):
    from services.artwork_scan import indexed_cards_for_show

    _cards_setup(test_db, tmp_path)
    _card_override(test_db, scope="slot", slot="S02E02", drive_id="second", file="cards/Andor (2022) {tvdb-393189} - S02E02.jpg")
    _card_override(test_db, scope="slot", slot="S02E01", drive_id="second", file="cards/gone.jpg")
    cards = indexed_cards_for_show(test_db, title="Andor", year=2022, tvdb_id=393189)
    assert sorted(cards) == ["S01E01", "S02E01", "S02E02"]
    assert "/second/" in cards["S02E02"]                # the pin, though season 2 is the first drive's
    assert "/first/" in cards["S02E01"]                 # a pin whose file is gone changes nothing
    assert sorted(indexed_cards_for_show(test_db, title="Andor", year=2022, tvdb_id=393189, season=1)) == ["S01E01"]


def test_indexed_cards_find_a_shows_pick_by_tmdb_id_before_its_title(test_db, tmp_path):
    from models.poster_override import PosterOverride
    from services.artwork_scan import indexed_cards_for_show

    _cards_setup(test_db, tmp_path)
    test_db.add(PosterOverride(media_type="show", title="Andor: A Star Wars Story", year=2022, tmdb_id=83867, domain="artwork", scope="set", drive_id="second"))
    test_db.add(PosterOverride(media_type="show", title="Other", year=2022, domain="artwork", scope="set", drive_id="second"))
    test_db.commit()

    assert "/second/" in indexed_cards_for_show(test_db, title="Andor", year=2022, tvdb_id=393189, tmdb_id=83867)["S02E01"]
    # With no TMDB id to go by, the pick saved under another title is not found, and neither is another show's.
    assert "/first/" in indexed_cards_for_show(test_db, title="Andor", year=2022, tvdb_id=393189)["S02E01"]


def test_indexed_cards_match_by_any_shared_id_and_by_title_only_with_no_id(test_db, tmp_path):
    from models.artwork import Artwork
    from services.artwork_scan import indexed_cards_for_show

    _cards_setup(test_db, tmp_path)
    root = tmp_path / "first" / "cards"
    for name, ids in (
        ("Andor (2022) {tmdb-83867} - S03E01.jpg", {"tmdb_id": 83867}),   # tagged with the other id the show has
        ("Andor (2022) - S04E01.jpg", {}),                                # no id: title and year decide
        ("Andor (2022) {tvdb-111} - S05E01.jpg", {"tvdb_id": 111}),       # another show of the same name
        ("Andor (2022) {imdb-tt999} - S06E01.jpg", {"imdb_id": "tt999"}), # no id in common with the show
        ("Andor (1999) - S07E01.jpg", {"year": 1999}),                    # no id, another year
    ):
        (root / name).write_bytes(b"card")
        test_db.add(Artwork(artwork_drive_id="first", artwork_type="card", file_name=name, file_path=str(root / name),
                            title="Andor", **{"year": 2022, **ids}))
    test_db.commit()

    cards = indexed_cards_for_show(test_db, title="Andor", year=2022, tvdb_id=393189, tmdb_id=83867)
    assert sorted(cards) == ["S01E01", "S02E01", "S03E01", "S04E01"]


def test_webhook_places_the_imported_seasons_cards(test_db, tmp_path):
    import modules.upload as asset_upload_module
    from services.asset_upload import AssetUploadService

    dest = _cards_setup(test_db, tmp_path)
    service = AssetUploadService(test_db, upload_delay_ms=0)
    payload = {"media_type": "show", "title": "Andor", "year": 2022, "tvdb_id": 393189, "tmdb_id": None, "imdb_id": None, "season_number": 2}

    assert asset_upload_module._place_webhook_cards(test_db, service, payload) == 1
    folder = dest / "Andor (2022) {tvdb-393189}"
    assert sorted(p.name for p in folder.iterdir()) == ["S02E01.jpg", "poster.jpg"] and (folder / "S02E01.jpg").read_bytes() == b"first-s2e1"
    assert asset_upload_module._place_webhook_cards(test_db, service, payload) == 0     # already there


def test_webhook_places_no_cards_while_the_cards_type_is_off(test_db, tmp_path):
    import modules.upload as asset_upload_module
    from services.asset_upload import AssetUploadService

    dest = _cards_setup(test_db, tmp_path, include=("posters", "logo"))
    payload = {"media_type": "show", "title": "Andor", "year": 2022, "tvdb_id": 393189, "season_number": 2}
    assert asset_upload_module._place_webhook_cards(test_db, AssetUploadService(test_db, upload_delay_ms=0), payload) == 0
    assert [p.name for p in (dest / "Andor (2022) {tvdb-393189}").iterdir()] == ["poster.jpg"]


def test_webhook_uses_the_arrs_folder_for_a_show_with_nothing_placed(test_db, tmp_path):
    import modules.upload as asset_upload_module
    from services.asset_upload import AssetUploadService

    dest = _cards_setup(test_db, tmp_path)
    (dest / "Andor (2022) {tvdb-393189}" / "poster.jpg").unlink()
    (dest / "Andor (2022) {tvdb-393189}").rmdir()
    payload = {"media_type": "show", "title": "Andor", "year": 2022, "tvdb_id": 393189, "season_number": 1, "series_folder": "Andor (2022) {tvdb-393189}"}
    assert asset_upload_module._place_webhook_cards(test_db, AssetUploadService(test_db, upload_delay_ms=0), payload) == 1
    assert [p.name for p in (dest / "Andor (2022) {tvdb-393189}").iterdir()] == ["S01E01.jpg"]


# ── logo, background and square art: placed with the title's posters ────────

SHOW = "Timberlake (2026) {tmdb-343253} {tvdb-485612}"
SHOW_PAYLOAD = {"media_type": "show", "title": "Timberlake", "year": 2026, "tmdb_id": 343253, "tvdb_id": 485612, "imdb_id": None, "season_number": 1}


def _artwork_setup(test_db, tmp_path, *, include=("posters", "logo", "background", "squareart")):
    """Two artwork drives, indexed as a sync leaves them: the show's logo on both, its background
    on the second only, and files that are not the show's."""
    import json as _json
    from models.artwork import Artwork
    from models.artwork_drive import ArtworkDrive
    from models.setting import upsert_setting
    from services.artwork_sync import parse_artwork_title
    from util.data.extract import extract_ids, extract_year

    files = {
        "first": {"logos": [f"{SHOW} - logo.png", "Other Show (2020) {tvdb-1} - logo.png"]},
        "second": {"logos": [f"{SHOW} - logo.png", "Timberlake (1999) {tvdb-999} - logo.png"],
                   "backgrounds": [f"{SHOW} - background.jpg"], "squareart": [f"{SHOW} - squareart.jpg"]},
    }
    kinds = {"logos": "logo", "backgrounds": "background", "squareart": "squareart"}
    drives = []
    for name, folders in files.items():
        # the second drive does not take square art, so the file in its folder is not its to give
        drive = ArtworkDrive(name=name, drive_id=name, subscribed=True, custom_path=str(tmp_path / name),
                             synced_types="logo,background,squareart" if name == "first" else "logo,background")
        test_db.add(drive)
        test_db.flush()
        drives.append(drive)
        for folder, names in folders.items():
            (tmp_path / name / folder).mkdir(parents=True)
            for file_name in names:
                path = tmp_path / name / folder / file_name
                path.write_bytes(f"{name}-{file_name}".encode())
                tmdb_id, tvdb_id, imdb_id = extract_ids(file_name)
                test_db.add(Artwork(artwork_drive_id=name, artwork_type=kinds[folder], file_name=file_name, file_path=str(path),
                                    title=parse_artwork_title(file_name), year=extract_year(file_name), tmdb_id=tmdb_id, tvdb_id=tvdb_id, imdb_id=imdb_id))
    upsert_setting(test_db, "artwork_drive_priority", _json.dumps({"drive_ids": [d.id for d in drives]}))
    upsert_setting(test_db, "asset_renamer_include", _json.dumps(list(include)))
    test_db.commit()


def _boxes(boxes, *tvdb_ids):
    return [{key: box.get(key) for key in ("title", "year", "tmdb_id", "tvdb_id", "type", "slots", "slot_runners", "files", "_priority")}
            for box in boxes if box.get("tvdb_id") in tvdb_ids]


def test_a_titles_indexed_artwork_is_what_a_drive_scan_finds_for_it(test_db, tmp_path):
    from services.artwork_scan import indexed_artwork_boxes_for_title, scan_artwork_drive_boxes

    _artwork_setup(test_db, tmp_path)
    indexed = indexed_artwork_boxes_for_title(test_db, title="Timberlake", tmdb_id=343253, tvdb_id=485612)

    # the other show never comes along; the same name with another id does, for the rename's match to turn down
    assert sorted(box["tvdb_id"] for box in indexed) == [999, 485612]
    assert _boxes(indexed, 485612, 999) == _boxes(scan_artwork_drive_boxes(test_db), 485612, 999)
    slots = _boxes(indexed, 485612)[0]["slots"]
    assert "/first/" in slots["logo"] and "/second/" in slots["background"]    # each slot from the first drive that has it
    assert slots["square"] is None                                             # a type its drive does not take


def _index_a_file(test_db, path, artwork_type, **fields):
    from models.artwork import Artwork

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"art")
    test_db.add(Artwork(artwork_drive_id=path.parts[-3], artwork_type=artwork_type, file_name=path.name, file_path=str(path), **fields))
    test_db.commit()


def test_indexed_artwork_leaves_out_cards_and_files_no_longer_on_disk(test_db, tmp_path):
    from models.artwork_drive import ArtworkDrive
    from services.artwork_scan import indexed_artwork_boxes_for_title

    _artwork_setup(test_db, tmp_path)
    test_db.query(ArtworkDrive).filter(ArtworkDrive.drive_id == "first").one().synced_types = "logo,background,squareart,card"
    _index_a_file(test_db, tmp_path / "first" / "cards" / f"{SHOW} - S01E01.jpg", "card", title="Timberlake", year=2026, tvdb_id=485612)
    (tmp_path / "first" / "logos" / f"{SHOW} - logo.png").unlink()

    box = _boxes(indexed_artwork_boxes_for_title(test_db, title="Timberlake", tvdb_id=485612), 485612)[0]
    assert "/second/" in box["slots"]["logo"] and box["slots"]["episodes"] == {}


def test_indexed_artwork_goes_by_each_id_and_by_a_title_that_is_not_blank(test_db, tmp_path):
    from services.artwork_scan import indexed_artwork_boxes_for_title

    _artwork_setup(test_db, tmp_path)
    logos = tmp_path / "first" / "logos"
    _index_a_file(test_db, logos / "{tmdb-5} - logo.png", "logo", title="", tmdb_id=5)
    _index_a_file(test_db, logos / "{tvdb-6} - logo.png", "logo", title="", tvdb_id=6)
    _index_a_file(test_db, logos / "{imdb-tt7} - logo.png", "logo", title="", imdb_id="tt7")

    def found(**by):
        return [(box["tmdb_id"], box["tvdb_id"], box["imdb_id"]) for box in indexed_artwork_boxes_for_title(test_db, **by)]

    assert found(title="  ") == []          # a blank title is no name to share
    assert found(title="", tmdb_id=5) == [(5, None, None)]
    assert found(title="", tvdb_id=6) == [(None, 6, None)]
    assert found(title="", imdb_id="tt7") == [(None, None, "tt7")]


def test_indexed_artwork_finds_a_title_with_letters_outside_ascii_by_its_name(test_db, tmp_path):
    from services.artwork_scan import indexed_artwork_boxes_for_title

    _artwork_setup(test_db, tmp_path)
    _index_a_file(test_db, tmp_path / "first" / "logos" / "RTÉ Gold (2020) - logo.png", "logo", title="RTÉ Gold", year=2020)

    assert [box["title"] for box in indexed_artwork_boxes_for_title(test_db, title="rtÉ gold")] == ["RTÉ Gold"]


def _posters_setup(test_db, tmp_path, monkeypatch, *, poster_names):
    """One poster drive and a destination, as the webhook's rename pass reads them; the library holds both shows."""
    from asset_helpers import _series

    posters = tmp_path / "posters"
    posters.mkdir()
    for name in poster_names:
        (posters / name).write_bytes(f"poster-{name}".encode())
    dest = tmp_path / "assets"
    dest.mkdir()
    test_db.add(Drive(id=1, name="Custom One", drive_id="custom-1", style_type="Custom", subscribed=True, is_custom=True, custom_path=str(posters)))
    test_db.add(Setting(key="poster_destination", value=str(dest)))
    test_db.add(Setting(key="poster_drive_priority", value=json.dumps({"drive_ids": [1]})))
    job = Job(job_type="asset_upload_webhook", status="pending", progress=0, message="Queued")
    test_db.add(job)
    test_db.commit()
    media = {
        "movies": [], "collections": [],
        "shows": [{**_series("Timberlake", 2026, "Timberlake (2026) {tvdb-485612}", tvdb_id=485612), "tmdb_id": 343253},
                  _series("Other Show", 2020, "Other Show (2020) {tvdb-1}", tvdb_id=1),
                  _series("Timberlake", 1999, "Timberlake (1999) {tvdb-999}", tvdb_id=999)],
    }
    monkeypatch.setattr("services.asset_renamer.AssetRenamerService.get_media_from_instances", lambda self, **_k: media)
    return dest, job


def _placed(dest):
    return sorted(str(path.relative_to(dest)) for path in dest.rglob("*") if path.is_file() and "tmp" not in path.relative_to(dest).parts)


def test_the_webhook_rename_places_a_new_titles_artwork_with_its_posters(test_db, tmp_path, monkeypatch):
    import modules.upload as asset_upload_module

    _artwork_setup(test_db, tmp_path)
    dest, job = _posters_setup(test_db, tmp_path, monkeypatch, poster_names=[f"{SHOW}.jpg", f"{SHOW} - Season 1.jpg", "Other Show (2020) {tvdb-1}.jpg"])

    summary = asset_upload_module._run_webhook_preupload_rename_pass(test_db, job, dict(SHOW_PAYLOAD), artwork=True)

    assert summary["rename"]["success"] is True
    folder = "Timberlake (2026) {tvdb-485612}"
    # the show's own files and nothing else: not the other show's, not its namesake's
    assert _placed(dest) == [f"{folder}/Season01.jpg", f"{folder}/background.jpg", f"{folder}/logo.png", f"{folder}/poster.jpg"]
    assert (dest / folder / "logo.png").read_bytes().startswith(b"first-")          # the first drive in priority order
    assert (dest / folder / "background.jpg").read_bytes().startswith(b"second-")
    assert not (dest / "tmp" / folder / "logo.png").exists()                        # artwork is never staged


def test_the_webhook_rename_follows_the_drive_picked_as_the_titles_artwork_set(test_db, tmp_path, monkeypatch):
    import modules.upload as asset_upload_module
    from models.poster_override import PosterOverride

    _artwork_setup(test_db, tmp_path)
    dest, job = _posters_setup(test_db, tmp_path, monkeypatch, poster_names=[f"{SHOW}.jpg"])
    test_db.add(PosterOverride(media_type="show", title="Timberlake", year=2026, domain="artwork", scope="set", drive_id="second"))
    test_db.commit()

    asset_upload_module._run_webhook_preupload_rename_pass(test_db, job, dict(SHOW_PAYLOAD, season_number=None), artwork=True)

    assert (dest / "Timberlake (2026) {tvdb-485612}" / "logo.png").read_bytes().startswith(b"second-")


def test_the_webhook_rename_places_only_the_artwork_types_selected(test_db, tmp_path, monkeypatch):
    import modules.upload as asset_upload_module

    _artwork_setup(test_db, tmp_path, include=("posters", "background"))
    dest, job = _posters_setup(test_db, tmp_path, monkeypatch, poster_names=[f"{SHOW}.jpg"])

    asset_upload_module._run_webhook_preupload_rename_pass(test_db, job, dict(SHOW_PAYLOAD, season_number=None), artwork=True)

    folder = "Timberlake (2026) {tvdb-485612}"
    assert _placed(dest) == [f"{folder}/background.jpg", f"{folder}/poster.jpg"]


@pytest.mark.parametrize("artwork, include", [(False, ("posters", "logo", "background", "squareart")), (True, ("posters", "card"))])
def test_the_webhook_rename_places_no_artwork_for_a_job_that_sends_none_or_while_the_types_are_off(test_db, tmp_path, monkeypatch, artwork, include):
    import modules.upload as asset_upload_module

    _artwork_setup(test_db, tmp_path, include=include)
    dest, job = _posters_setup(test_db, tmp_path, monkeypatch, poster_names=[f"{SHOW}.jpg"])

    if artwork:
        assert asset_upload_module._title_artwork_for_rename(test_db, dict(SHOW_PAYLOAD)) == (None, None)
    asset_upload_module._run_webhook_preupload_rename_pass(test_db, job, dict(SHOW_PAYLOAD, season_number=None), artwork=artwork)

    assert _placed(dest) == ["Timberlake (2026) {tvdb-485612}/poster.jpg"]


def test_the_webhook_looks_a_titles_artwork_up_by_its_ids_and_by_its_name(test_db, tmp_path):
    import modules.upload as asset_upload_module

    _artwork_setup(test_db, tmp_path)

    def found(**payload):
        boxes, slots = asset_upload_module._title_artwork_for_rename(test_db, payload)
        return sorted(box["tvdb_id"] for box in boxes or []), slots

    everything = {"logo", "background", "square"}
    assert found(title="Its Name Elsewhere", tvdb_id=485612) == ([485612], everything)
    assert found(title="Its Name Elsewhere", tmdb_id=343253) == ([485612], everything)
    assert found(title="timberlake") == ([999, 485612], everything)
    assert found(title="Nothing Of This Name", tvdb_id=4242) == ([], None)


@pytest.mark.parametrize("asset_type, target, goes", [
    ("shows", "show", True), ("movies", "show", False), ("movies", "movie", True), ("shows", "movie", False),
    (None, "show", True), (None, "movie", True),
])
def test_the_webhook_narrowing_goes_by_type_except_for_artwork_which_names_none(test_db, asset_type, target, goes):
    from services.asset_renamer import AssetRenamerService

    kept, _ = AssetRenamerService(test_db)._filter_assets_for_target(
        [{"title": "Timberlake", "year": 2026, "type": asset_type}], target_media_type=target, target_title="Timberlake",
        target_year=2026, target_tmdb_id=None, target_tvdb_id=None, target_imdb_id=None, target_season_number=None,
    )
    assert bool(kept) is goes


def test_the_webhook_rename_places_a_titles_artwork_when_the_drives_hold_no_poster_for_it(test_db, tmp_path, monkeypatch):
    import modules.upload as asset_upload_module

    _artwork_setup(test_db, tmp_path)
    dest, job = _posters_setup(test_db, tmp_path, monkeypatch, poster_names=["Other Show (2020) {tvdb-1}.jpg"])

    asset_upload_module._run_webhook_preupload_rename_pass(test_db, job, dict(SHOW_PAYLOAD), artwork=True)

    folder = "Timberlake (2026) {tvdb-485612}"
    assert _placed(dest) == [f"{folder}/background.jpg", f"{folder}/logo.png"]
    # and the job finds it there to send, as the title's own
    service = asset_upload_module.AssetUploadService(test_db)
    assert asset_upload_module._has_destination_artwork_for_target(service, "show", "Timberlake", SHOW_PAYLOAD) is True
    other = {"title": "Other Show", "year": 2020, "tvdb_id": 1}
    assert asset_upload_module._has_destination_artwork_for_target(service, "show", "Other Show", other) is False
