"""Asset discovery, selection and matching: no-id assets, index candidates, target
media type, stale-item guards, show folder keys, and unmatched-reason diagnosis."""

import json
from pathlib import Path

from models.asset_upload import AssetUploadRecord
from models.setting import Setting
from services.asset_upload import AssetOutcome, AssetUploadService, format_outcome_breakdown, format_unmatched_reasons
from asset_upload_fakes import _FakePlexItem, wrap_item


def test_service_selected_libraries_invalid_json_returns_configuration_error(test_db):
    service = AssetUploadService(test_db)

    test_db.add(
        Setting(
            key="plex_library_config",
            value="{invalid-json",
        )
    )
    test_db.commit()

    selected, error = service._get_selected_libraries([
        {"name": "Plex", "url": "http://localhost:32400", "api_key": "token"}
    ])

    assert selected == {}
    assert error == service.ERROR_INVALID_LIBRARY_CONFIG


def test_service_library_override_invalid_json_returns_error_tuple(test_db):
    service = AssetUploadService(test_db)

    test_db.add(
        Setting(
            key="asset_upload_library_override",
            value="{invalid-json",
        )
    )
    test_db.commit()

    enabled, configs, error = service._load_asset_upload_library_override()

    assert enabled is False
    assert configs == []
    assert error is not None
    assert "Invalid Asset Upload library override configuration" in error


def test_service_get_arr_instances_invalid_json_returns_empty_list(test_db):
    service = AssetUploadService(test_db)

    test_db.add(
        Setting(
            key=service.SETTING_RADARR_INSTANCES,
            value="{invalid-json",
        )
    )
    test_db.commit()

    instances = service._get_arr_instances(service.SETTING_RADARR_INSTANCES)
    assert instances == []


def test_asset_upload_ambiguous_no_id_asset_is_skipped(test_db, monkeypatch):
    """No-ID assets matching both movie and show sections should be skipped as ambiguous when no collection candidate exists."""
    service = AssetUploadService(test_db)
    asset = {
        "media_key": "thefall",
        "path": "/tmp/posters/The_Fall/poster.jpg",
        "display_name": "The Fall",
        "asset_type": "main",
    }
    index = {
        "movies": {"thefall": [_FakePlexItem("movie", "The Fall", 2006, "Movies")]},
        "shows": {"thefall": [_FakePlexItem("show", "The Fall", 2013, "TV Shows")]},
        "collections": {"thefall": []},
    }

    info_messages: list[str] = []

    def _capture_info(_tag, message, **_context):
        info_messages.append(message)

    monkeypatch.setattr("services.asset_upload.log_info", _capture_info)

    outcome = service._upload_asset(
        asset,
        index,
        dry_run=True,
    )

    assert outcome.uploaded == 0
    assert outcome.matched is False
    assert outcome.skip_reason == "type_unresolved"
    assert outcome.plex_targets == 0
    assert outcome.media_counts == service._empty_media_upload_counts()
    assert any("Skipping ambiguous no-ID asset" in message for message in info_messages)


def test_asset_upload_no_id_asset_prefers_collection_when_type_unknown(test_db):
    """No-ID assets should prefer collections when no explicit type signal is available."""
    service = AssetUploadService(test_db)
    asset = {
        "media_key": "alien",
        "path": "/tmp/posters/Alien/poster.jpg",
        "display_name": "Alien",
        "asset_type": "main",
    }
    index = {
        "movies": {"alien": [_FakePlexItem("movie", "Alien", 1979, "Movies")]},
        "shows": {"alien": []},
        "collections": {"alien": [_FakePlexItem("collection", "Alien Collection", None, "Movies")]},
    }

    outcome = service._upload_asset(
        asset,
        index,
        dry_run=True,
    )

    assert outcome.uploaded == 1
    assert outcome.matched is True
    assert outcome.plex_targets == 1
    assert outcome.media_counts["collections"] == 1
    assert outcome.media_counts["movies"] == 0


def test_asset_upload_no_id_asset_prefers_collection_over_arr_movie_hint(test_db):
    """No-ID assets with Plex collection candidates should resolve to collections, even if ARR has a movie match."""
    service = AssetUploadService(test_db)
    asset = {
        "media_key": "alien",
        "path": "/tmp/posters/Alien/poster.jpg",
        "display_name": "Alien",
        "asset_type": "main",
    }
    index = {
        "movies": {"alien": [_FakePlexItem("movie", "Alien", 1979, "Movies")]},
        "shows": {"alien": []},
        "collections": {"alien": [_FakePlexItem("collection", "Alien Collection", None, "Movies")]},
    }
    arr_availability = {
        "movies": {"alien": {"has_file": True}},
        "shows": {},
    }

    outcome = service._upload_asset(
        asset,
        index,
        dry_run=True,
        arr_availability=arr_availability,
    )

    assert outcome.uploaded == 1
    assert outcome.matched is True
    assert outcome.plex_targets == 1
    assert outcome.media_counts["collections"] == 1
    assert outcome.media_counts["movies"] == 0


def test_asset_upload_discovery_excludes_tmp_assets_nested_anywhere(test_db, tmp_path):
    """Uploader discovery should ignore staged tmp files even when tmp is nested below destination root."""
    destination = tmp_path / "root"
    processed = destination / "assets" / "Zootopia (2016)" / "poster.jpg"
    staged = destination / "assets" / "tmp" / "Zootopia (2016)" / "poster.jpg"

    processed.parent.mkdir(parents=True, exist_ok=True)
    staged.parent.mkdir(parents=True, exist_ok=True)
    processed.write_bytes(b"processed")
    staged.write_bytes(b"staged")

    service = AssetUploadService(test_db)
    assets = service._discover_local_assets(destination)
    asset_paths = {str(asset.get("path")) for asset in assets}

    assert str(processed) in asset_paths
    assert str(staged) not in asset_paths


def test_asset_upload_no_id_asset_falls_back_to_collection_when_untyped_only(test_db):
    """No-ID assets should fallback to collections only when section-typed matches are absent."""
    service = AssetUploadService(test_db)
    asset = {
        "media_key": "middleearth",
        "path": "/tmp/posters/Middle_Earth/poster.jpg",
        "display_name": "Middle Earth",
        "asset_type": "main",
    }
    index = {
        "movies": {"middleearth": []},
        "shows": {"middleearth": []},
        "collections": {"middleearth": [_FakePlexItem("collection", "Middle Earth", None, "Movies")]},
    }

    outcome = service._upload_asset(
        asset,
        index,
        dry_run=True,
    )

    assert outcome.uploaded == 1
    assert outcome.matched is True
    assert outcome.plex_targets == 1
    assert outcome.media_counts["collections"] == 1
    assert outcome.media_counts["movies"] == 0


def test_asset_upload_matches_show_by_tvdb_id_when_title_key_misses(test_db):
    """Uploader should match by tvdb ID key even when normalized title key differs."""
    service = AssetUploadService(test_db)
    asset = {
        "media_key": "pluribus2025",
        "path": "/tmp/Pluribus (2025) {tvdb-436457}/poster.jpg",
        "display_name": "Pluribus (2025) {tvdb-436457}",
        "asset_type": "main",
    }
    index = {
        "movies": {},
        "shows": {
            "plur1bus2025": [_FakePlexItem("show", "Plur1bus", 2025, "4k TV Shows")],
            "id:tvdb:436457": [_FakePlexItem("show", "Plur1bus", 2025, "4k TV Shows")],
        },
        "collections": {},
    }

    outcome = service._upload_asset(
        asset,
        index,
        dry_run=True,
    )

    assert outcome.uploaded == 1
    assert outcome.matched is True
    assert outcome.plex_targets == 1
    assert outcome.media_counts["shows"] == 1


def test_discover_local_assets_sorted_show_then_seasons(test_db, tmp_path):
    """Discovery returns assets grouped by title, main poster before seasons, seasons ascending."""
    show_dir = tmp_path / "Chicago Fire (2012)"
    show_dir.mkdir(parents=True, exist_ok=True)
    # Create on disk in deliberately scrambled order.
    for name in ["Season03.jpg", "Season01.jpg", "poster.jpg", "Season14.jpg", "Season02.jpg"]:
        (show_dir / name).write_bytes(b"x")

    service = AssetUploadService(test_db)
    assets = service._discover_local_assets(tmp_path)

    order = [
        (a.get("asset_type"), a.get("season_number"))
        for a in assets
        if a.get("media_key") == "chicagofire"
    ]
    assert order == [
        ("main", None),
        ("season", 1),
        ("season", 2),
        ("season", 3),
        ("season", 14),
    ]


def test_missing_show_match_logged_once_per_run(test_db, monkeypatch):
    """When a show isn't in Plex yet, its season assets log the no-match line once, not per season."""
    messages = []
    monkeypatch.setattr("services.asset_upload.log_debug", lambda _tag, msg, **_kw: messages.append(msg))

    service = AssetUploadService(test_db)
    index = {"movies": {}, "shows": {}, "collections": {}}
    for season in (1, 2, 3):
        asset = {
            "media_key": "chicagofire",
            "display_name": "Chicago Fire",
            "asset_type": "season",
            "path": f"/tmp/Chicago Fire/Season{season:02d}.jpg",
            "season_number": season,
            "folder_year": 2012,
        }
        service._upload_asset(asset, index, dry_run=True, media_type_filter="show")

    missing_lines = [m for m in messages if "can't be applied yet" in m]
    assert len(missing_lines) == 1
    assert "Chicago Fire" in missing_lines[0]
    assert "no server show match" in missing_lines[0]  # no *arr index, so no availability claim


def test_no_match_log_level_depends_on_run_type(test_db, monkeypatch):
    """No-match lines are INFO for full runs (auditing) but DEBUG for single/webhook uploads."""
    info_msgs, debug_msgs = [], []
    monkeypatch.setattr("services.asset_upload.log_info", lambda _t, m, **_k: info_msgs.append(m))
    monkeypatch.setattr("services.asset_upload.log_debug", lambda _t, m, **_k: debug_msgs.append(m))

    service = AssetUploadService(test_db)
    asset = {
        "media_key": "nomatch",
        "path": "/tmp/No Match (2020)/poster.jpg",
        "display_name": "No Match",
        "asset_type": "main",
        "folder_year": 2020,
    }
    index = {"movies": {}, "shows": {}, "collections": {}}

    service._quiet_unmatched_logging = False  # full run
    service._upload_asset(asset, index, dry_run=True, media_type_filter="movie")
    assert any("No server match for asset" in m for m in info_msgs)
    assert not any("No server match for asset" in m for m in debug_msgs)

    info_msgs.clear()
    debug_msgs.clear()
    service._quiet_unmatched_logging = True  # single/webhook upload
    service._upload_asset(asset, index, dry_run=True, media_type_filter="movie")
    assert any("No server match for asset" in m for m in debug_msgs)
    assert not any("No server match for asset" in m for m in info_msgs)

    # A webhook retry finds the same: not said twice
    service._upload_asset(asset, index, dry_run=True, media_type_filter="movie")
    assert sum("No server match for asset" in m for m in debug_msgs) == 1


def test_run_single_upload_series_season_only_processes_season_asset(test_db, monkeypatch):
    """Series single upload with season_number should only process season poster assets."""
    service = AssetUploadService(test_db)

    monkeypatch.setattr(service, "_get_destination_dir", lambda: "/tmp/organized")
    monkeypatch.setattr(service, "_get_plex_instances", lambda: [{"name": "Plex", "url": "http://plex", "api_key": "token"}])
    monkeypatch.setattr(service, "_get_selected_libraries", lambda instances: ({"Plex": [{"key": "1", "type": "show", "title": "TV"}]}, None))
    monkeypatch.setattr(
        service,
        "_build_plex_index",
        lambda instances, selected: (
            {"movies": {}, "shows": {}, "collections": {}},
            [{"instance": "Plex", "library": "TV", "section_type": "show", "items": 0, "collections": 0}],
        ),
    )
    monkeypatch.setattr(service, "_build_arr_availability_index", lambda *args, **kwargs: {})

    assets = [
        {"media_key": "theshow", "asset_type": "main", "path": "/tmp/organized/The Show/poster.jpg"},
        {"media_key": "theshow", "asset_type": "season", "season_number": 1, "path": "/tmp/organized/The Show/Season01.jpg"},
        {"media_key": "theshow", "asset_type": "season", "season_number": 2, "path": "/tmp/organized/The Show/Season02.jpg"},
    ]
    monkeypatch.setattr(service, "_discover_local_assets", lambda destination: assets)

    processed_paths = []

    def _fake_upload_asset(asset, index, dry_run, **kwargs):
        processed_paths.append(asset["path"])
        return AssetOutcome(1, True, 1, service._empty_media_upload_counts())

    monkeypatch.setattr(service, "_upload_asset", _fake_upload_asset)

    result = service.run_single_upload(
        media_type="show",
        title="The Show",
        year=None,
        season_number=2,
        dry_run=True,
    )

    assert result["success"] is True
    assert result["stats"]["scanned"] == 1
    assert processed_paths == ["/tmp/organized/The Show/Season02.jpg"]


def test_run_single_upload_prefers_id_matched_asset_over_title_overlap(test_db, monkeypatch):
    """Single upload should select ID-matched movie asset instead of title-overlap collection-style folder."""
    service = AssetUploadService(test_db)

    monkeypatch.setattr(service, "_get_destination_dir", lambda: "/tmp/organized")
    monkeypatch.setattr(service, "_get_plex_instances", lambda: [{"name": "Plex", "url": "http://plex", "api_key": "token"}])
    monkeypatch.setattr(service, "_get_selected_libraries", lambda instances: ({"Plex": [{"key": "1", "type": "movie", "title": "Movies"}]}, None))
    monkeypatch.setattr(
        service,
        "_build_plex_index",
        lambda instances, selected: (
            {"movies": {}, "shows": {}, "collections": {}},
            [{"instance": "Plex", "library": "Movies", "section_type": "movie", "items": 0, "collections": 0}],
        ),
    )
    monkeypatch.setattr(service, "_build_arr_availability_index", lambda *args, **kwargs: {})

    assets = [
        {
            "media_key": "zootopia",
            "asset_type": "main",
            "path": "/tmp/organized/Zootopia/poster.jpg",
        },
        {
            "media_key": "zootopia2016",
            "asset_type": "main",
            "path": "/tmp/organized/Zootopia (2016) {tmdb-269149} {imdb-tt2948356}/poster.jpg",
        },
    ]
    monkeypatch.setattr(service, "_discover_local_assets", lambda destination: assets)

    processed_paths = []

    def _fake_upload_asset(asset, index, dry_run, **kwargs):
        processed_paths.append(asset["path"])
        return AssetOutcome(1, True, 1, service._empty_media_upload_counts())

    monkeypatch.setattr(service, "_upload_asset", _fake_upload_asset)

    result = service.run_single_upload(
        media_type="movie",
        title="Zootopia",
        year=2016,
        tmdb_id=269149,
        imdb_id="tt2948356",
        dry_run=True,
    )

    assert result["success"] is True
    assert result["stats"]["scanned"] == 1
    assert processed_paths == ["/tmp/organized/Zootopia (2016) {tmdb-269149} {imdb-tt2948356}/poster.jpg"]


def test_select_local_assets_for_target_collection_suffix_stripped(test_db):
    """_select_local_assets_for_target should find a local asset named 'X' when
    the search title is 'X Collection' (source drives often append the suffix)."""
    service = AssetUploadService(test_db)

    # Destination has folder "Men in Black" (no suffix),
    # but user searched for "Men in Black Collection" (from source drive).
    asset = {
        "media_key": "meninblack",
        "path": "/assets/Men in Black/poster.jpg",
        "display_name": "Men in Black",
        "asset_type": "main",
    }

    result = service._select_local_assets_for_target(
        [asset],
        media_type="collection",
        title="Men in Black Collection",
        year=None,
    )

    assert len(result) == 1
    assert result[0]["media_key"] == "meninblack"


def test_select_local_assets_for_target_collection_no_suffix_also_added(test_db):
    """_select_local_assets_for_target should find a local asset named 'X Collection'
    when the search title is 'X' (reverse case: destination has suffix)."""
    service = AssetUploadService(test_db)

    asset = {
        "media_key": "meninblackcollection",
        "path": "/assets/Men in Black Collection/poster.jpg",
        "display_name": "Men in Black Collection",
        "asset_type": "main",
    }

    result = service._select_local_assets_for_target(
        [asset],
        media_type="collection",
        title="Men in Black",
        year=None,
    )

    assert len(result) == 1
    assert result[0]["media_key"] == "meninblackcollection"


def test_select_local_assets_for_target_id_match_ignores_year_mismatch(test_db):
    """An asset matched by a unique ID must not be discarded by the year filter when
    the on-disk folder year disagrees with the Plex-reported year (regression: folder
    'Michael (2025)' vs Plex year 2026 caused the webhook to skip the upload)."""
    service = AssetUploadService(test_db)

    # Destination folder named (2025) but Plex reports the movie as 2026.
    asset = {
        "media_key": "michael2025",
        "path": "/assets/Michael (2025) {tmdb-936075} {imdb-tt11378946}/poster.jpg",
        "display_name": "Michael",
        "asset_type": "main",
        "folder_year": 2025,
    }

    result = service._select_local_assets_for_target(
        [asset],
        media_type="movie",
        title="Michael",
        year=2026,
        tmdb_id=936075,
        imdb_id="tt11378946",
    )

    assert len(result) == 1
    assert result[0]["path"] == "/assets/Michael (2025) {tmdb-936075} {imdb-tt11378946}/poster.jpg"


def _arr_knows(service, monkeypatch, *, movies=(), shows=()):
    """An Arr index holding these (folder, title, year, ids) titles, keyed as the real one keys them."""
    index = {"movies": {}, "shows": {}}
    for group, titles in (("movies", movies), ("shows", shows)):
        for folder, title, year, ids in titles:
            entry = {name: ids.get(name) for name in ("tmdb_id", "tvdb_id", "imdb_id")}
            for key in service._availability_keys_for_item(title=title, year=year, folder=f"/media/{folder}", **ids):
                index[group][key] = entry
    monkeypatch.setattr(service, "_build_arr_availability_index", lambda *args, **kwargs: index)


def _placed_files(service, *paths):
    return [service._parse_asset_folder_file(Path("/assets") / path) for path in paths]


def _picked(assets):
    return [str(Path(asset["path"]).relative_to("/assets")) for asset in assets]


def test_single_upload_finds_a_folder_whose_title_the_server_shows_translated(test_db, monkeypatch):
    """A German library shows 'Die Verurteilten'; the folder is Radarr's 'The Shawshank Redemption (1994)'
    with no ids in its name. Radarr's ids for that folder are the server's, so the file is the title's."""
    service = AssetUploadService(test_db)
    _arr_knows(service, monkeypatch, movies=[
        ("The Shawshank Redemption (1994)", "The Shawshank Redemption", 1994, {"tmdb_id": 278, "imdb_id": "tt0111161"}),
    ])
    files = _placed_files(service, "The Shawshank Redemption (1994)/poster.jpg", "The Green Mile (1999)/poster.jpg")

    picked = service._select_local_assets_for_target(
        files, media_type="movie", title="Die Verurteilten", year=1994, tmdb_id=278, imdb_id="tt0111161",
    )

    assert _picked(picked) == ["The Shawshank Redemption (1994)/poster.jpg"]


def test_single_upload_finds_a_translated_show_in_a_folder_with_no_year(test_db, monkeypatch):
    """Sonarr names a show's folder without a year unless the title has one."""
    service = AssetUploadService(test_db)
    _arr_knows(service, monkeypatch, shows=[("Money Heist", "Money Heist", 2017, {"tvdb_id": 327417, "imdb_id": "tt6468322"})])
    files = _placed_files(service, "Money Heist/poster.jpg", "Money Heist/Season01.jpg", "Dark/poster.jpg")
    target = dict(media_type="show", title="Haus des Geldes", year=2017, tvdb_id=327417, tmdb_id=71446)

    assert _picked(service._select_local_assets_for_target(files, **target)) == ["Money Heist/poster.jpg", "Money Heist/Season01.jpg"]
    assert _picked(service._select_local_assets_for_target(files, season_number=1, **target)) == ["Money Heist/Season01.jpg"]


def test_a_same_named_folder_of_another_year_is_not_taken_through_the_arr(test_db, monkeypatch):
    """Radarr holds the 2007 Hairspray only. The 1988 folder has no title of its own year there,
    so it does not borrow the 2007 one's ids and stays out of the 2007 movie's upload."""
    service = AssetUploadService(test_db)
    _arr_knows(service, monkeypatch, movies=[("Hairspray (2007)", "Hairspray", 2007, {"tmdb_id": 2976, "imdb_id": "tt0427327"})])
    files = _placed_files(service, "Hairspray (1988)/poster.jpg", "Hairspray (2007)/poster.jpg")

    picked = service._select_local_assets_for_target(files, media_type="movie", title="Hairspray", year=2007, tmdb_id=2976)

    assert _picked(picked) == ["Hairspray (2007)/poster.jpg"]


def test_full_run_folder_keeps_to_its_own_movie_when_the_arr_holds_only_a_namesake(test_db, monkeypatch, tmp_path):
    """Both Hairsprays are on the server, Radarr holds the 2007 one only. The 1988 folder has no ids
    in its name: it takes neither the 2007 movie's ids nor its download status from Radarr, so its
    poster goes to the 1988 movie."""
    service = AssetUploadService(test_db)
    _arr_knows(service, monkeypatch, movies=[("Hairspray (2007)", "Hairspray", 2007, {"tmdb_id": 2976, "imdb_id": "tt0427327"})])
    arr = service._get_arr_availability_index()
    arr["movies"]["hairspray::2007"]["has_file"] = False   # not downloaded: says nothing about the 1988 movie
    (tmp_path / "Hairspray (1988)").mkdir()
    (tmp_path / "Hairspray (1988)" / "poster.jpg").write_bytes(b"x")
    asset = service._parse_asset_folder_file(tmp_path / "Hairspray (1988)" / "poster.jpg")
    first, remake = _FakePlexItem("movie", "Hairspray", 1988, "Movies"), _FakePlexItem("movie", "Hairspray", 2007, "Movies")
    first.provider_ids, remake.provider_ids = {"tmdb": "11054"}, {"tmdb": "2976"}
    index = {"movies": {"hairspray": [first, remake], "id:tmdb:11054": [first], "id:tmdb:2976": [remake]}, "shows": {}, "collections": {}}

    ids = service._arr_id_keys_for_asset(asset, arr)
    outcome = service._upload_asset(asset, index, dry_run=True, arr_availability=arr)

    assert ids == []
    assert service._resolve_index_candidates(index["movies"], asset["media_key"], ids, 1988, asset["folder_name"]) == [first]
    assert (outcome.uploaded, outcome.media_counts["movies"]) == (1, 1)
    assert service._year_discrepancies == []   # nothing was matched by an id of another year


def test_a_folder_one_year_off_its_arr_title_is_still_that_title(test_db, monkeypatch):
    """Radarr has Michael as 2026, the placed folder says 2025: one year off is the same movie.
    Two years off is not, and neither is a year with a namesake on each side of it."""
    service = AssetUploadService(test_db)
    _arr_knows(service, monkeypatch, movies=[
        ("Michael (2026)", "Michael", 2026, {"tmdb_id": 936075, "imdb_id": "tt11378946"}),
        ("Twins (1988)", "Twins", 1988, {"tmdb_id": 9493}),
        ("Twins (1990)", "Twins", 1990, {"tmdb_id": 111}),
    ])
    movies = service._get_arr_availability_index()["movies"]
    off_by_one, off_by_two, between_two = _placed_files(
        service, "Michael (2025)/poster.jpg", "Michael (2024)/poster.jpg", "Twins (1989)/poster.jpg")

    assert service._arr_title_of_folder(movies, off_by_one)["tmdb_id"] == 936075
    assert service._arr_title_of_folder(movies, off_by_two) is None
    assert service._arr_title_of_folder(movies, between_two) is None
    picked = service._select_local_assets_for_target(
        [off_by_one, off_by_two], media_type="movie", title="Michael – Der Film", year=2026, tmdb_id=936075,
    )
    assert _picked(picked) == ["Michael (2025)/poster.jpg"]


def _filed_on_server(kind, title, year, folder, **ids):
    """A server item with these ids, kept on disk in this folder, and the index a job holds for it."""
    item = _FakePlexItem(kind, title, year, "Filme")
    item.provider_ids = {name: str(value) for name, value in ids.items()}
    item.paths = [f"/media/{folder}/file.mkv" if kind == "movie" else f"/media/{folder}"]
    group = {"movie": "movies", "show": "shows"}[kind]
    index = {"movies": {}, "shows": {}, "collections": {}}
    service_key = AssetUploadService._movie_folder_key if kind == "movie" else AssetUploadService._show_folder_key
    index[group][service_key(None, item)] = [item]
    for name, value in ids.items():
        index[group][f"id:{name}:{value}"] = [item]
    return index


def test_single_upload_finds_a_translated_title_that_is_in_no_arr(test_db):
    """No Radarr at all. The server shows 'Der Pate' and keeps it in 'The Godfather (1972)', the
    placed folder's name: the file is the title's, as a full run has it."""
    service = AssetUploadService(test_db)
    files = _placed_files(service, "The Godfather (1972)/poster.jpg", "The Godfather Part II (1974)/poster.jpg")
    index = _filed_on_server("movie", "Der Pate", 1972, "The Godfather (1972)", tmdb=238, imdb="tt0068646")
    target = dict(media_type="movie", title="Der Pate", year=1972, tmdb_id=238, imdb_id="tt0068646")

    assert _picked(service._select_local_assets_for_target(files, index=index, **target)) == ["The Godfather (1972)/poster.jpg"]
    # a caller that hands over no index reads the job's last search, so every step of a job agrees
    service._preflight_context_cache = (None, Path("/assets"), index, [])
    assert _picked(service._select_local_assets_for_target(files, **target)) == ["The Godfather (1972)/poster.jpg"]


def test_a_namesake_folder_of_another_year_is_not_the_servers_folder_for_the_title(test_db):
    """Both Hairsprays are kept in folders that share a name once the year is off. The server's
    folder for the 2007 one is 'Hairspray (2007)', so the 1988 folder stays out."""
    service = AssetUploadService(test_db)
    files = _placed_files(service, "Hairspray (1988)/poster.jpg", "Hairspray (2007)/poster.jpg")
    index = _filed_on_server("movie", "Hairspray - Haare krause, Liebe pur", 2007, "Hairspray (2007)", tmdb=2976)
    first = _FakePlexItem("movie", "Hairspray", 1988, "Filme")
    first.provider_ids, first.paths = {"tmdb": "11054"}, ["/media/Hairspray (1988)/file.mkv"]
    index["movies"]["hairspray"].append(first)

    picked = service._select_local_assets_for_target(
        files, media_type="movie", title="Hairspray - Haare krause, Liebe pur", year=2007, tmdb_id=2976, index=index,
    )

    assert _picked(picked) == ["Hairspray (2007)/poster.jpg"]


def test_a_folder_with_ids_of_its_own_is_not_taken_by_its_name(test_db):
    """A folder whose own ids are another title's stays that title's, whatever the server's folder is called."""
    service = AssetUploadService(test_db)
    files = _placed_files(service, "The Godfather (1972) {tmdb-999}/poster.jpg")
    index = _filed_on_server("movie", "Der Pate", 1972, "The Godfather (1972) {tmdb-999}", tmdb=238)

    picked = service._select_local_assets_for_target(files, media_type="movie", title="Der Pate", year=1972, tmdb_id=238, index=index)

    assert picked == []


def test_run_single_upload_sends_the_file_of_a_translated_title(test_db, monkeypatch):
    """The whole single upload, picked from a German library: the file is found and sent on."""
    service = AssetUploadService(test_db)
    monkeypatch.setattr(service, "_get_destination_dir", lambda: "/assets")
    monkeypatch.setattr(service, "_get_plex_instances", lambda: [{"name": "Plex", "url": "http://plex", "api_key": "token"}])
    monkeypatch.setattr(service, "_get_selected_libraries", lambda instances: ({"Plex": [{"key": "1", "type": "movie", "title": "Filme"}]}, None))
    monkeypatch.setattr(service, "_build_plex_index", lambda instances, selected: (
        {"movies": {}, "shows": {}, "collections": {}},
        [{"instance": "Plex", "library": "Filme", "section_type": "movie", "items": 0, "collections": 0}],
    ))
    _arr_knows(service, monkeypatch, movies=[("The Godfather (1972)", "The Godfather", 1972, {"tmdb_id": 238, "imdb_id": "tt0068646"})])
    files = _placed_files(service, "The Godfather (1972)/poster.jpg", "The Godfather Part II (1974)/poster.jpg")
    monkeypatch.setattr(service, "_discover_local_assets", lambda destination: files)
    sent = []
    monkeypatch.setattr(service, "_upload_asset", lambda asset, index, dry_run, **kwargs: (
        sent.append(asset["path"]) or AssetOutcome(1, True, 1, service._empty_media_upload_counts())
    ))

    result = service.run_single_upload(media_type="movie", title="Der Pate", year=1972, tmdb_id=238, imdb_id="tt0068646", dry_run=True)

    assert result["success"] is True
    assert sent == ["/assets/The Godfather (1972)/poster.jpg"]


def test_select_local_assets_for_target_title_match_still_year_filtered(test_db):
    """Without an ID match, the year filter must still reject a folder whose year
    differs from the target (e.g. 'Hairspray (1988)' should not satisfy a 2007 lookup)."""
    service = AssetUploadService(test_db)

    asset = {
        "media_key": "hairspray",
        "path": "/assets/Hairspray (1988)/poster.jpg",
        "display_name": "Hairspray",
        "asset_type": "main",
        "folder_year": 1988,
    }

    result = service._select_local_assets_for_target(
        [asset],
        media_type="movie",
        title="Hairspray",
        year=2007,
    )

    assert result == []


def test_resolve_index_candidates_id_match_trusts_id_over_year(test_db):
    """A unique ID match against a Plex item is authoritative: a folder year that
    disagrees with the Plex item's year (folder 'Michael (2025)' vs Plex year 2026)
    must NOT discard the ID match and force a retry."""
    service = AssetUploadService(test_db)

    plex_item = _FakePlexItem("movie", "Michael", year=2026, rating_key="m1")
    index_map = {"id:tmdb:936075": [plex_item], "id:imdb:tt11378946": [plex_item]}

    result = service._resolve_index_candidates(
        index_map,
        media_key="michael",
        asset_id_keys=["id:tmdb:936075", "id:imdb:tt11378946"],
        folder_year=2025,
    )

    assert len(result) == 1
    assert result[0] is plex_item


def test_resolve_index_candidates_id_match_prefers_year_when_multiple(test_db):
    """When a single ID key maps to multiple Plex items, the folder year is still
    used to narrow to the year-correct one (year as tie-breaker, not a reject)."""
    service = AssetUploadService(test_db)

    item_2025 = _FakePlexItem("movie", "Michael", year=2025, rating_key="m1")
    item_2026 = _FakePlexItem("movie", "Michael", year=2026, rating_key="m2")
    index_map = {"id:tmdb:936075": [item_2025, item_2026]}

    result = service._resolve_index_candidates(
        index_map,
        media_key="michael",
        asset_id_keys=["id:tmdb:936075"],
        folder_year=2025,
    )

    assert result == [item_2025]


def test_note_year_discrepancy_records_id_match_with_year_mismatch(test_db):
    """An ID-matched upload whose folder year disagrees with the Plex item year should be
    recorded (for log/Discord surfacing) without blocking the upload."""
    service = AssetUploadService(test_db)
    service._year_discrepancies = []

    asset = {
        "media_key": "michael",
        "display_name": "Michael (2025)",
        "path": "/assets/Michael (2025) {tmdb-936075} {imdb-tt11378946}/poster.jpg",
        "asset_type": "main",
        "folder_year": 2025,
    }
    matched_items = [_FakePlexItem("movie", "Michael", year=2026, rating_key="m1")]

    service._note_year_discrepancy(asset, matched_items, ["id:tmdb:936075"], asset["path"])

    assert service._year_discrepancies == [
        {"title": "Michael (2025)", "folder_year": 2025, "plex_year": 2026}
    ]

    # Idempotent: re-recording the same discrepancy does not duplicate it.
    service._note_year_discrepancy(asset, matched_items, ["id:tmdb:936075"], asset["path"])
    assert len(service._year_discrepancies) == 1


def test_note_year_discrepancy_silent_when_years_match(test_db):
    """No discrepancy is recorded when the folder year matches the Plex item year."""
    service = AssetUploadService(test_db)
    service._year_discrepancies = []

    asset = {"media_key": "michael", "folder_year": 2026, "asset_type": "main"}
    matched_items = [_FakePlexItem("movie", "Michael", year=2026)]

    service._note_year_discrepancy(asset, matched_items, ["id:tmdb:936075"], "/p")

    assert service._year_discrepancies == []


def test_note_year_discrepancy_skipped_for_title_only_match(test_db):
    """Without an ID match (title-only), a year mismatch should not be flagged as an ID
    discrepancy — title matches are already year-filtered upstream."""
    service = AssetUploadService(test_db)
    service._year_discrepancies = []

    asset = {"media_key": "michael", "folder_year": 2025, "asset_type": "main"}
    matched_items = [_FakePlexItem("movie", "Michael", year=2026)]

    service._note_year_discrepancy(asset, matched_items, [], "/p")

    assert service._year_discrepancies == []


def test_format_year_discrepancy_text_empty_single_and_multiple():
    """The shared Discord/log formatter handles none, one, and many discrepancies."""
    import modules.upload as upload_module

    assert upload_module._format_year_discrepancy_text([]) == ""

    single = upload_module._format_year_discrepancy_text(
        [{"title": "Michael (2025)", "folder_year": 2025, "plex_year": 2026}]
    )
    assert "Michael (2025)" in single
    assert "server year 2026" in single
    assert "folder year 2025" in single

    many = upload_module._format_year_discrepancy_text(
        [
            {"title": "A", "folder_year": 2001, "plex_year": 2002},
            {"title": "B", "folder_year": 2003, "plex_year": 2004},
            {"title": "C", "folder_year": 2005, "plex_year": 2006},
            {"title": "D", "folder_year": 2007, "plex_year": 2008},
        ]
    )
    assert many.startswith("4 item(s)")
    assert "A, B, C" in many
    assert "(+1 more)" in many


# ---------------------------------------------------------------------------
# _resolve_target_media_type  — folder_year disambiguation
# ---------------------------------------------------------------------------


def _fake_movie(rating_key="m1"):
    return _FakePlexItem("movie", "300", year=2007, rating_key=rating_key)


def _fake_collection(rating_key="c1"):
    return _FakePlexItem("collection", "300", rating_key=rating_key)


def test_resolve_target_media_type_year_bearing_asset_not_redirected_to_collection(test_db):
    """An asset folder WITH a year (movie convention) must not be sent to a
    same-named collection even when both a movie and a collection exist in Plex."""
    service = AssetUploadService(test_db)

    asset = {
        "media_key": "300",
        "path": "/assets/300 (2007) {imdb-tt0416449} {tmdb-1271}/poster.jpg",
        "display_name": "300 (2007)",
        "asset_type": "main",
        "folder_year": 2007,
    }

    result, reason = service._resolve_target_media_type(
        asset,
        media_type_filter=None,
        arr_availability=None,
        movies_raw=[_fake_movie()],
        shows_raw=[],
        collections_raw=[_fake_collection()],
    )

    assert result == "movie", f"expected 'movie' but got {result!r} (reason={reason})"
    assert reason is None


def test_resolve_target_media_type_no_year_asset_goes_to_collection(test_db):
    """An asset folder WITHOUT a year (collection convention) should still be
    directed to the Plex collection when one exists for the same title."""
    service = AssetUploadService(test_db)

    asset = {
        "media_key": "300",
        "path": "/assets/300/poster.jpg",
        "display_name": "300",
        "asset_type": "main",
        "folder_year": None,
    }

    result, reason = service._resolve_target_media_type(
        asset,
        media_type_filter=None,
        arr_availability=None,
        movies_raw=[_fake_movie()],
        shows_raw=[],
        collections_raw=[_fake_collection()],
    )

    assert result == "collection", f"expected 'collection' but got {result!r} (reason={reason})"
    assert reason is None


def test_resolve_target_media_type_explicit_movie_filter_not_redirected(test_db):
    """When media_type_filter='movie' is set explicitly, the result must be
    'movie' even if a collection with that title also exists in Plex."""
    service = AssetUploadService(test_db)

    asset = {
        "media_key": "300",
        "path": "/assets/300 (2007) {tmdb-1271}/poster.jpg",
        "display_name": "300",
        "asset_type": "main",
        "folder_year": 2007,
    }

    result, reason = service._resolve_target_media_type(
        asset,
        media_type_filter="movie",
        arr_availability=None,
        movies_raw=[_fake_movie()],
        shows_raw=[],
        collections_raw=[_fake_collection()],
    )

    assert result == "movie", f"expected 'movie' but got {result!r} (reason={reason})"
    assert reason is None


def test_upload_asset_season_missing_in_plex_returns_seasons_missing_flag(test_db):
    """When the show exists in Plex but the season hasn't scanned yet,
    _upload_asset should return seasons_missing=1 so the retry loop knows
    to wait rather than treating it as already up-to-date."""
    service = AssetUploadService(test_db)

    class _ShowWithNoSeasons(_FakePlexItem):
        def seasons(self):
            return []  # show present, season not yet scanned

    asset = {
        "media_key": "legendofkorra2012",
        "asset_type": "season",
        "season_number": 1,
        "path": "/tmp/organized/The Legend of Korra (2012)/Season01.jpg",
        "display_name": "The Legend of Korra (2012)",
    }
    index = {
        "movies": {},
        "shows": {"legendofkorra2012": [_ShowWithNoSeasons("show", "The Legend of Korra", 2012, "TV Shows")]},
        "collections": {},
    }

    outcome = service._upload_asset(
        asset,
        index,
        dry_run=False,
    )

    assert outcome.uploaded == 0
    assert outcome.matched is True  # show was found in Plex
    assert outcome.seasons_missing == 1  # season not yet scanned — should trigger retry
    assert outcome.waiting["show"] == "The Legend of Korra (2012)" and outcome.waiting["part"] == "Season 01"
    assert outcome.waiting["where"].endswith("TV Shows")


def test_upload_asset_season_present_in_plex_returns_zero_seasons_missing(test_db):
    """When the show and season both exist in Plex, seasons_missing should be 0."""
    service = AssetUploadService(test_db)

    class _FakeSeason:
        def __init__(self, index):
            self.index = index

        def uploadPoster(self, filepath):
            pass

    class _ShowWithSeason(_FakePlexItem):
        def seasons(self):
            return [_FakeSeason(1)]

    asset = {
        "media_key": "legendofkorra2012",
        "asset_type": "season",
        "season_number": 1,
        "path": "/tmp/organized/The Legend of Korra (2012)/Season01.jpg",
        "display_name": "The Legend of Korra (2012)",
    }
    index = {
        "movies": {},
        "shows": {"legendofkorra2012": [_ShowWithSeason("show", "The Legend of Korra", 2012, "TV Shows")]},
        "collections": {},
    }

    outcome = service._upload_asset(
        asset,
        index,
        dry_run=True,
    )

    assert outcome.uploaded == 1
    assert outcome.matched is True
    assert outcome.seasons_missing == 0


# ---------------------------------------------------------------------------
# _item_library_name / _item_library_key — stale-item 404 resilience
# ---------------------------------------------------------------------------


class _RaisingAttr:
    """Simulates a plexapi item whose attribute access triggers a lazy reload
    that raises NotFound (the same exception path as a 404 stale-metadata ID)."""

    def __getattribute__(self, name):
        if name.startswith("_") or name == "__class__":
            return super().__getattribute__(name)
        raise Exception("(404) not_found; http://plex/library/metadata/99999 Not Found")


def test_item_library_name_returns_empty_string_on_404(test_db):
    """A 404-raising item parses to empty fields; _item_library_name returns ''."""
    service = AssetUploadService(test_db)
    stale_item = wrap_item(_RaisingAttr())
    result = service._item_library_name(stale_item)
    assert result == ""


def test_item_library_key_returns_empty_string_on_404(test_db):
    """A 404-raising item parses to empty fields; _item_library_key returns ''."""
    service = AssetUploadService(test_db)
    stale_item = wrap_item(_RaisingAttr())
    result = service._item_library_key(stale_item)
    assert result == ""


def test_item_library_name_returns_value_for_normal_item(test_db):
    """_item_library_name must still return the correct value for a valid item."""
    service = AssetUploadService(test_db)
    item = _FakePlexItem("movie", "The Da Vinci Code", library="Movies")
    result = service._item_library_name(item)
    assert result == "Movies"


def test_item_library_key_returns_value_for_normal_item(test_db):
    """_item_library_key must still return a key for a valid item."""
    service = AssetUploadService(test_db)
    item = _FakePlexItem("movie", "The Da Vinci Code", library="Movies", section_id=3, server_id="abc123")
    result = service._item_library_key(item)
    assert result == "abc123:3"


def test_is_asset_fully_cached_skips_stale_item_gracefully(test_db):
    """When a Plex item raises 404 on attribute access, the cache check must
    return False (treat as not cached) rather than crashing."""
    service = AssetUploadService(test_db)

    stale_item = wrap_item(_RaisingAttr())
    index = {
        "movies": {"davinci2006": [stale_item]},
        "shows": {},
        "collections": {},
    }
    asset = {
        "media_key": "davinci2006",
        "asset_type": "main",
        "season_number": None,
        "path": "/posters/The Da Vinci Code (2006)/poster.jpg",
        "display_name": "The Da Vinci Code (2006)",
        "folder_year": 2006,
    }

    result = service._is_asset_fully_cached_for_targets(
        asset,
        index=index,
        media_type_filter="movie",
        arr_availability=None,
    )

    assert result is False


# ---------------------------------------------------------------------------
# _show_folder_key
# ---------------------------------------------------------------------------


def test_show_folder_key_uses_locations_when_available(test_db):
    """Primary path: show.locations gives the folder directly, no episode traversal needed."""
    service = AssetUploadService(test_db)

    class _FakeShow:
        locations = ["/tv/Friday Night Lights (2006)"]
        title = "Friday Night Lights"
        year = 2006

    # normalize_titles strips the year, so (2006) is not in the result
    assert service._show_folder_key(wrap_item(_FakeShow())) == "fridaynightlights"


def test_show_folder_key_falls_back_to_title_and_year_without_paths(test_db):
    """No location from the server: the title+year key stands in for the folder name."""
    service = AssetUploadService(test_db)

    class _FakeShow:
        locations = None
        title = "Friday Night Lights"
        year = 2006

    assert service._show_folder_key(wrap_item(_FakeShow())) == "fridaynightlights"


# ---------------------------------------------------------------------------
# Unmatched reason breakdown — the scanned/matched gap has to explain itself
# ---------------------------------------------------------------------------


def test_diagnose_no_match_reports_year_mismatch_when_plex_has_other_year(test_db):
    """Title is in Plex but under a different year — not the same as 'not in Plex'."""
    service = AssetUploadService(test_db)
    index = {
        "movies": {"michael": [_FakePlexItem("movie", "Michael", 2026, "Movies")]},
        "shows": {},
        "collections": {},
    }

    assert service._diagnose_no_match(index, "michael", [], 2025) == "year_mismatch"
    assert service._diagnose_no_match(index, "michael", [], 2026) == "no_plex_match"
    assert service._diagnose_no_match(index, "nothinghere", [], 2025) == "no_plex_match"
    assert service._diagnose_no_match(index, "michael", [], None) == "no_plex_match"


def test_upload_asset_year_mismatch_is_counted_separately_from_missing(test_db):
    service = AssetUploadService(test_db)
    asset = {
        "media_key": "michael",
        "path": "/tmp/posters/Michael (2025)/poster.jpg",
        "display_name": "Michael (2025)",
        "asset_type": "main",
        "folder_year": 2025,
    }
    index = {
        "movies": {"michael": [_FakePlexItem("movie", "Michael", 2026, "Movies")]},
        "shows": {},
        "collections": {},
    }

    outcome = service._upload_asset(asset, index, dry_run=True, media_type_filter="movie")

    assert outcome.matched is False
    assert outcome.skip_reason == "year_mismatch"


def test_process_assets_accumulates_reasons_and_plex_targets(test_db, monkeypatch):
    """Run stats must carry the per-reason breakdown and the multi-library target count."""
    service = AssetUploadService(test_db)
    outcomes = [
        AssetOutcome(2, True, 2, {**service._empty_media_upload_counts(), "seasons": 2}),   # one file, two servers
        AssetOutcome(1, True, 1, {**service._empty_media_upload_counts(), "movies": 1}),
        AssetOutcome(0, False, 0, service._empty_media_upload_counts(), skip_reason="no_plex_match"),
        AssetOutcome(0, False, 0, service._empty_media_upload_counts(), skip_reason="year_mismatch"),
        AssetOutcome(0, False, 0, service._empty_media_upload_counts(), skip_reason="not_downloaded"),
    ]
    monkeypatch.setattr(service, "_upload_asset", lambda *a, **k: outcomes.pop(0))

    assets = [{"path": f"/tmp/{i}.jpg", "asset_type": "main"} for i in range(5)]
    stats = service._build_run_stats(assets, [])
    service._process_assets_for_upload(
        local_assets=assets,
        index={"movies": {}, "shows": {}, "collections": {}},
        stats=stats,
        dry_run=False,
        arr_availability={},
        remove_overlay_label=False,
    )

    assert stats["scanned"] == 5
    assert stats["matched"] == 2
    assert stats["plex_targets"] == 3
    assert stats["multi_library_assets"] == 1  # only the 2-target asset
    assert stats["unmatched_reasons"] == {
        "no_plex_match": 1,
        "year_mismatch": 1,
        "not_downloaded": 1,
        "type_unresolved": 0,
        "edition_pending": 0,
        "collection_shadowed": 0,
        "season_numbering_unverified": 0,
        "other_items_folder": 0,
    }
    # Per type: uploads count each server, files count each file once.
    assert (stats["media_upload_counts"]["seasons"], stats["media_upload_counts"]["movies"]) == (2, 1)
    assert (stats["media_file_counts"]["seasons"], stats["media_file_counts"]["movies"]) == (1, 1)
    # Buckets partition the scan: nothing is double-counted, nothing vanishes.
    assert stats["uploaded_files"] == 2
    assert stats["already_current"] == 0
    assert stats["awaiting_plex"] == 0
    assert (
        stats["uploaded_files"] + stats["already_current"] + stats["awaiting_plex"]
        + sum(stats["unmatched_reasons"].values()) + stats["errors"] == stats["scanned"]
    )


def test_format_unmatched_reasons_lists_only_non_zero_reasons():
    assert format_unmatched_reasons({"no_plex_match": 40, "year_mismatch": 0, "not_downloaded": 15}) == (
        "40 no server match, 15 not downloaded"
    )
    assert format_unmatched_reasons({"no_plex_match": 0}) == ""
    assert format_unmatched_reasons(None) == ""


def test_format_match_detail_buckets_account_for_every_scanned_file():
    from modules.upload import _format_match_detail

    detail = _format_match_detail({
        "scanned": 5715,
        "uploaded_files": 4,
        "already_current": 5648,
        "awaiting_plex": 2,
        "errors": 0,
        "unmatched_reasons": {"no_plex_match": 48, "year_mismatch": 9, "not_downloaded": 4},
    })

    assert detail == (
        "5,715 file(s): 4 uploaded, 5,648 already current, 2 waiting for a season, "
        "61 unmatched (48 no server match, 9 year differs, 4 not downloaded)"
    )

    clean = _format_match_detail({"scanned": 12, "uploaded_files": 0, "already_current": 12})
    assert clean == "12 file(s): 0 uploaded, 12 already current"


def test_format_match_detail_says_would_upload_on_a_dry_run():
    from modules.upload import _format_match_detail

    detail = _format_match_detail({"scanned": 3, "uploaded_files": 3, "already_current": 0}, dry_run=True)
    assert detail == "3 file(s): 3 would upload"


def test_format_match_detail_does_not_invent_unmatched_without_buckets():
    """A stats dict with no buckets must fall back, not report every file as unmatched."""
    from modules.upload import _format_match_detail

    detail = _format_match_detail({"scanned": 10, "matched": 8})
    assert detail == "10 file(s): 8 matched, 2 unmatched"


def test_season_poster_of_undownloaded_show_reports_not_downloaded(test_db):
    """A show with no Sonarr episodes is missing from Plex because of that — its season
    posters must report the same cause as the show's own poster, not 'no Plex match'."""
    service = AssetUploadService(test_db)
    asset = {
        "media_key": "gracepoint2014",
        "path": "/tmp/posters/Gracepoint (2014) {tvdb-276396}/Season01.jpg",
        "display_name": "Gracepoint (2014) {tvdb-276396}",
        "asset_type": "season",
        "season_number": 1,
        "folder_year": 2014,
    }
    index = {"movies": {}, "shows": {}, "collections": {}}
    arr_availability = {"shows": dict.fromkeys(("gracepoint2014", "gracepoint2014::2014"), {"has_episodes": False, "seasons": {}})}

    outcome = service._upload_asset(asset, index, dry_run=True, arr_availability=arr_availability)

    assert outcome.matched is False
    assert outcome.skip_reason == "not_downloaded"


def test_season_poster_of_downloaded_show_missing_from_plex_still_reports_no_match(test_db):
    """*arr has the episodes, so a Plex miss really is a match problem — keep saying so."""
    service = AssetUploadService(test_db)
    asset = {
        "media_key": "someshow2020",
        "path": "/tmp/posters/Some Show (2020)/Season01.jpg",
        "display_name": "Some Show (2020)",
        "asset_type": "season",
        "season_number": 1,
        "folder_year": 2020,
    }
    index = {"movies": {}, "shows": {}, "collections": {}}
    arr_availability = {"shows": dict.fromkeys(("someshow2020", "someshow2020::2020"), {"has_episodes": True, "seasons": {1: True}})}

    outcome = service._upload_asset(asset, index, dry_run=True, arr_availability=arr_availability)

    assert outcome.matched is False
    assert outcome.skip_reason == "no_plex_match"


def test_season_poster_without_arr_configured_falls_back_to_match_diagnosis(test_db):
    """No *arr index means no availability opinion — don't invent one."""
    service = AssetUploadService(test_db)
    asset = {
        "media_key": "someshow2020",
        "path": "/tmp/posters/Some Show (2020)/Season01.jpg",
        "display_name": "Some Show (2020)",
        "asset_type": "season",
        "season_number": 1,
        "folder_year": 2020,
    }
    index = {"movies": {}, "shows": {}, "collections": {}}

    outcome = service._upload_asset(asset, index, dry_run=True, arr_availability=None)

    assert outcome.matched is False
    assert outcome.skip_reason == "no_plex_match"


# ── collection folders shadowing a year-tagged title ───────────────────────

def _shadow_asset(path="/assets/The Dark Knight/poster.jpg"):
    return {
        "media_key": "thedarkknight", "path": path, "display_name": "The Dark Knight",
        "asset_type": "main", "season_number": None, "folder_year": None, "shadowed_by_year": True,
    }


def _dark_knight_index(with_collection: bool):
    movie = _FakePlexItem("movie", "The Dark Knight : Le Chevalier noir", 2008, "Films", rating_key="155")
    index = {"movies": {"thedarkknight": [movie]}, "shows": {}, "collections": {}}
    if with_collection:
        index["collections"]["thedarkknight"] = [
            _FakePlexItem("collection", "The Dark Knight", None, "Films", rating_key="900")
        ]
    return index


def test_discover_marks_yearless_folder_shadowed_by_year_tagged_sibling(test_db, tmp_path):
    """Plex names a TMDB collection without the suffix, so its folder ('The Dark Knight') shares
    a media key with the first film's folder. Discovery flags the yearless one, posters and
    artwork alike; a yearless folder with no such sibling is a normal collection."""
    for name in ("The Dark Knight", "The Dark Knight (2008) {tmdb-155}", "Marvel"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "poster.jpg").write_bytes(b"img")
    (tmp_path / "The Dark Knight" / "background.jpg").write_bytes(b"img")

    service = AssetUploadService(test_db)
    posters = {Path(a["path"]).parent.name: a for a in service._get_local_assets(tmp_path)}
    artwork = {Path(a["path"]).parent.name: a for a in service._discover_local_artwork(tmp_path)}

    assert posters["The Dark Knight"].get("shadowed_by_year") is True
    assert "shadowed_by_year" not in posters["The Dark Knight (2008) {tmdb-155}"]
    assert "shadowed_by_year" not in posters["Marvel"]
    assert artwork["The Dark Knight"].get("shadowed_by_year") is True


def test_shadowed_collection_folder_is_not_applied_to_the_movie(test_db):
    """No collection on the server + a year-tagged sibling folder: the yearless folder is a
    stale collection poster and must not fall through to the movie (with or without *arr)."""
    service = AssetUploadService(test_db)
    arr = {"movies": {"thedarkknight": {"has_file": True, "tmdb_id": 155}}, "shows": {}}

    for availability in (arr, None):
        outcome = service._upload_asset(
            _shadow_asset(), _dark_knight_index(False), dry_run=True, arr_availability=availability
        )
        assert outcome.uploaded == 0
        assert outcome.matched is False
        assert outcome.skip_reason == "collection_shadowed"


def test_shadowed_collection_folder_still_goes_to_its_collection(test_db):
    service = AssetUploadService(test_db)

    outcome = service._upload_asset(_shadow_asset(), _dark_knight_index(True), dry_run=True)

    assert outcome.media_counts == {"movies": 0, "shows": 0, "seasons": 0, "collections": 1}


def test_shadowed_collection_poster_once_applied_to_movie_releases_sibling_cache(test_db, tmp_path):
    """Before this guard the collection poster reached the movie, and the movie's own poster is
    cached as current, so Plex would keep the wrong image for good. Drop both records so the
    movie's poster re-applies; unrelated records stay."""
    coll = tmp_path / "The Dark Knight" / "poster.jpg"
    own = tmp_path / "The Dark Knight (2008) {tmdb-155}" / "poster.jpg"
    other = tmp_path / "Other (2000) {tmdb-9}" / "poster.jpg"
    for f in (coll, own, other):
        f.parent.mkdir()
        f.write_bytes(b"img")
    for path, kinds in ((coll, ["movies"]), (own, ["movies"]), (other, ["movies"])):
        test_db.add(AssetUploadRecord(
            file_path=str(path), file_mtime=path.stat().st_mtime,
            uploaded_media_types=json.dumps(kinds), uploaded_to_rating_keys=json.dumps(["155"]),
        ))
    test_db.commit()

    service = AssetUploadService(test_db)
    shadowed = next(a for a in service._get_local_assets(tmp_path) if a["path"] == str(coll))
    outcome = service._upload_asset(shadowed, _dark_knight_index(False), dry_run=False)

    assert outcome.skip_reason == "collection_shadowed"
    remaining = {r.file_path for r in test_db.query(AssetUploadRecord).all()}
    assert remaining == {str(other)}


def test_shadowed_collection_poster_never_misapplied_keeps_caches(test_db, tmp_path):
    coll = tmp_path / "The Dark Knight" / "poster.jpg"
    own = tmp_path / "The Dark Knight (2008) {tmdb-155}" / "poster.jpg"
    for f in (coll, own):
        f.parent.mkdir()
        f.write_bytes(b"img")
    test_db.add(AssetUploadRecord(
        file_path=str(coll), file_mtime=coll.stat().st_mtime, uploaded_media_types=json.dumps(["collections"]),
    ))
    test_db.add(AssetUploadRecord(file_path=str(own), file_mtime=own.stat().st_mtime, uploaded_media_types=json.dumps(["movies"])))
    test_db.commit()

    service = AssetUploadService(test_db)
    shadowed = next(a for a in service._get_local_assets(tmp_path) if a["path"] == str(coll))
    service._upload_asset(shadowed, _dark_knight_index(False), dry_run=False)

    assert test_db.query(AssetUploadRecord).count() == 2


# ---------------------------------------------------------------------------
# Id-less server items matched by their exact on-disk folder name
# ---------------------------------------------------------------------------

def _idless_show(title, year, location, rating_key, library="Anime"):
    show = _FakePlexItem("show", title, year=year, library=library, rating_key=rating_key)
    show.paths = [location]
    return show


def test_resolve_index_candidates_keeps_idless_folder_twin_beside_id_hit(test_db):
    """HAMA/legacy-agent Plex items carry no ids and live only under the plain key; an exact
    folder-name match keeps them beside the Jellyfin id hit instead of being skipped silently."""
    service = AssetUploadService(test_db)
    jellyfin = _FakePlexItem("show", "Attack on Titan", year=2013, library="Anime", rating_key="jf1")
    jellyfin.provider_ids = {"tvdb": "267440"}
    plex = _idless_show("Attack on Titan", 2013, "/data/anime/Attack on Titan (2013) {tvdb-267440}", "px1")
    index_map = {"id:tvdb:267440": [jellyfin], "attackontitan": [jellyfin, plex]}

    both = service._resolve_index_candidates(
        index_map, media_key="attackontitan", asset_id_keys=["id:tvdb:267440"], folder_year=2013,
        folder_name="Attack on Titan (2013) {tvdb-267440}",
    )
    assert both == [jellyfin, plex]
    # Without a folder name the id hit alone is returned, as before.
    assert service._resolve_index_candidates(
        index_map, media_key="attackontitan", asset_id_keys=["id:tvdb:267440"], folder_year=2013,
    ) == [jellyfin]


def test_resolve_index_candidates_folder_twin_ignores_the_servers_year(test_db):
    """Plex reported 1970 for Pokemon; the folder is still 'Pokémon (1997) {tvdb-76703}'."""
    service = AssetUploadService(test_db)
    plex = _idless_show("Pokemon", 1970, "/data/anime/Pokémon (1997) {tvdb-76703}", "px2")
    index_map = {"pokemon": [plex]}

    assert service._resolve_index_candidates(
        index_map, media_key="pokemon", asset_id_keys=["id:tvdb:76703"], folder_year=1997,
        folder_name="Pokémon (1997) {tvdb-76703}",
    ) == [plex]
    # The old behaviour without a folder name: nothing, so the retry loop waits.
    assert service._resolve_index_candidates(
        index_map, media_key="pokemon", asset_id_keys=["id:tvdb:76703"], folder_year=1997,
    ) == []


def test_resolve_index_candidates_folder_twin_needs_exact_name_and_no_ids(test_db):
    """Years deliberately disagree with the folder, so only the twin rule could return these."""
    service = AssetUploadService(test_db)
    other_name = _idless_show("Attack on Titan", 1970, "/data/anime/Shingeki no Kyojin", "px3")
    tagged = _FakePlexItem("show", "Attack on Titan", year=1970, library="Anime", rating_key="px4")
    tagged.provider_ids = {"tvdb": "999"}
    tagged.paths = ["/data/anime/Attack on Titan (2013) {tvdb-267440}"]
    index_map = {"attackontitan": [other_name, tagged]}

    assert service._resolve_index_candidates(
        index_map, media_key="attackontitan", asset_id_keys=["id:tvdb:267440"], folder_year=2013,
        folder_name="Attack on Titan (2013) {tvdb-267440}",
    ) == []


def test_parse_asset_folder_file_records_the_folder_name(test_db):
    service = AssetUploadService(test_db)
    parsed = service._parse_asset_folder_file(Path("/assets/Attack on Titan (2013) {tvdb-267440}/Season01.jpg"))
    assert parsed["folder_name"] == "Attack on Titan (2013) {tvdb-267440}"
    assert parsed["asset_type"] == "season" and parsed["folder_year"] == 2013


def test_upload_asset_withholds_season_posters_from_idless_folder_twin(test_db):
    """The show poster can go to a folder-matched item; season posters can't, because an id-less
    item's season numbering (AniDB mode) can't be checked against the poster set's. The server's
    year is wrong here, so only the folder rule reaches the show."""
    service = AssetUploadService(test_db)
    plex = _idless_show("Attack on Titan", 1970, "/data/anime/Attack on Titan (2013) {tvdb-267440}", "px5")
    index = {"movies": {}, "shows": {"attackontitan": [plex]}, "collections": {}}
    asset = {
        "media_key": "attackontitan", "asset_type": "season", "season_number": 1,
        "path": "/assets/Attack on Titan (2013) {tvdb-267440}/Season01.jpg",
        "display_name": "Attack on Titan (2013) {tvdb-267440}", "folder_year": 2013,
        "folder_name": "Attack on Titan (2013) {tvdb-267440}",
    }

    outcome = service._upload_asset(asset, index, dry_run=True)

    assert outcome.uploaded == 0 and outcome.matched is False
    assert outcome.skip_reason == "season_numbering_unverified"
    assert format_unmatched_reasons({"season_numbering_unverified": 1}) == "1 season numbering unverified"


def test_upload_asset_keeps_season_posters_for_idless_show_matched_by_title_and_year(test_db):
    """A Personal Media style show matched by the long-standing title+year path keeps getting
    season posters; the withholding only covers shows reachable through the folder rule."""
    service = AssetUploadService(test_db)

    class _FakeSeason:
        def __init__(self, index):
            self.index = index

    class _ShowWithSeason(_FakePlexItem):
        def seasons(self):
            return [_FakeSeason(1)]

    plex = _ShowWithSeason("show", "Attack on Titan", year=2013, library="Anime", rating_key="px7")
    plex.paths = ["/data/anime/Attack on Titan (2013) {tvdb-267440}"]
    index = {"movies": {}, "shows": {"attackontitan": [plex]}, "collections": {}}
    asset = {
        "media_key": "attackontitan", "asset_type": "season", "season_number": 1,
        "path": "/assets/Attack on Titan (2013) {tvdb-267440}/Season01.jpg",
        "display_name": "Attack on Titan (2013) {tvdb-267440}", "folder_year": 2013,
        "folder_name": "Attack on Titan (2013) {tvdb-267440}",
    }

    outcome = service._upload_asset(asset, index, dry_run=True)

    assert outcome.matched is True and outcome.uploaded == 1


def test_upload_asset_applies_main_poster_to_idless_folder_twin(test_db):
    service = AssetUploadService(test_db)
    jellyfin = _FakePlexItem("show", "Attack on Titan", year=2013, library="Anime", rating_key="jf6", server_id="jf")
    jellyfin.provider_ids = {"tvdb": "267440"}
    plex = _idless_show("Attack on Titan", 2013, "/data/anime/Attack on Titan (2013) {tvdb-267440}", "px6")
    index = {"movies": {}, "shows": {"id:tvdb:267440": [jellyfin], "attackontitan": [jellyfin, plex]}, "collections": {}}
    asset = {
        "media_key": "attackontitan", "asset_type": "main", "season_number": None,
        "path": "/assets/Attack on Titan (2013) {tvdb-267440}/poster.jpg",
        "display_name": "Attack on Titan (2013) {tvdb-267440}", "folder_year": 2013,
        "folder_name": "Attack on Titan (2013) {tvdb-267440}",
    }

    outcome = service._upload_asset(asset, index, dry_run=True, media_type_filter="show")

    assert outcome.matched is True
    assert outcome.plex_targets == 2
    assert outcome.uploaded == 2


def test_asset_upload_discovery_skips_tmp_folders_regardless_of_case_and_keeps_root_files(test_db, tmp_path):
    destination = tmp_path / "root"
    kept_folder = destination / "Zootopia (2016)" / "poster.jpg"
    kept_root = destination / "Zootopia (2016).jpg"
    staged = destination / "TMP" / "Zootopia (2016)" / "poster.jpg"
    for path in (kept_folder, staged):
        path.parent.mkdir(parents=True, exist_ok=True)
    kept_folder.write_bytes(b"p")
    kept_root.write_bytes(b"p")
    staged.write_bytes(b"s")

    assets = AssetUploadService(test_db)._discover_local_assets(destination)

    assert {str(a.get("path")) for a in assets} == {str(kept_folder), str(kept_root)}


def test_process_assets_keeps_what_waits_for_a_season(test_db, monkeypatch):
    service = AssetUploadService(test_db)
    entry = {"show": "Reacher (2022)", "part": "Season 01", "where": "4k TV Shows"}
    outcomes = [
        AssetOutcome(0, True, 1, service._empty_media_upload_counts(), seasons_missing=1, waiting=entry),
        AssetOutcome(0, True, 1, service._empty_media_upload_counts()),
    ]
    monkeypatch.setattr(service, "_upload_asset", lambda *a, **k: outcomes.pop(0))

    assets = [{"path": f"/tmp/{i}.jpg", "asset_type": "season"} for i in range(2)]
    stats = service._build_run_stats(assets, [])
    service._process_assets_for_upload(
        local_assets=assets,
        index={"movies": {}, "shows": {}, "collections": {}},
        stats=stats,
        dry_run=False,
        arr_availability={},
        remove_overlay_label=False,
    )

    assert stats["awaiting_plex"] == 1 and stats["awaiting_items"] == [entry]
    assert "  - Reacher (2022): Season 01 (4k TV Shows)" in format_outcome_breakdown("poster", stats, dry_run=False)


def _girl_taken_and_man_down(tmp_path, *, season_poster=True):
    """A show folder named only by its TMDB TV id (296523), beside the folder of the unrelated
    movie holding TMDB movie id 296523."""
    show_dir = tmp_path / "Girl Taken (2026) {tmdb-296523}"
    show_dir.mkdir()
    (show_dir / "poster.jpg").write_bytes(b"x")
    if season_poster:
        (show_dir / "Season01.jpg").write_bytes(b"x")
    movie_dir = tmp_path / "Man Down (2015) {tmdb-296523}"
    movie_dir.mkdir()
    (movie_dir / "poster.jpg").write_bytes(b"x")


def _man_down():
    return _FakePlexItem("movie", "Man Down", 2015, "Movies", rating_key="42548")


def _girl_taken():
    return _FakePlexItem("show", "Girl Taken", 2026, "TV Shows", rating_key="777")


def _collision_index(*, show=True):
    man_down, girl_taken = _man_down(), _girl_taken()
    return {
        "movies": {"mandown": [man_down], "id:tmdb:296523": [man_down]},
        "shows": {"girltaken": [girl_taken], "id:tmdb:296523": [girl_taken]} if show else {},
        "collections": {},
    }


_RADARR_KNOWS_THE_NUMBER = {"movies": {"id:tmdb:296523": {"has_file": True}}, "shows": {}}


def _main_poster(service, tmp_path, folder_prefix):
    return next(
        a for a in service._discover_local_assets(tmp_path)
        if a["asset_type"] == "main" and a["folder_name"].startswith(folder_prefix)
    )


def test_discover_marks_folder_with_season_posters_as_series(test_db, tmp_path):
    """A folder holding SeasonNN posters is a show's: its main poster resolves to series even
    when its name carries only a TMDB id."""
    _girl_taken_and_man_down(tmp_path)
    service = AssetUploadService(test_db)

    mains = {a["folder_name"]: a for a in service._discover_local_assets(tmp_path) if a["asset_type"] == "main"}

    assert service._infer_media_type_filter_from_asset(mains["Girl Taken (2026) {tmdb-296523}"]) == "show"
    assert service._infer_media_type_filter_from_asset(mains["Man Down (2015) {tmdb-296523}"]) is None


def test_upload_asset_show_folder_does_not_reach_movie_with_same_tmdb_number(test_db, tmp_path):
    """Full run: the show folder's poster is not uploaded to the movie sharing its TMDB number,
    even when Radarr knows that movie by the number and the show is not in the index."""
    _girl_taken_and_man_down(tmp_path)
    service = AssetUploadService(test_db)

    outcome = service._upload_asset(
        _main_poster(service, tmp_path, "Girl Taken"), _collision_index(show=False),
        dry_run=True, arr_availability=_RADARR_KNOWS_THE_NUMBER,
    )

    assert outcome.uploaded == 0 and outcome.media_counts["movies"] == 0


def test_movie_webhook_keeps_the_movies_own_folder_over_a_show_with_same_tmdb_number(test_db, tmp_path):
    """Movie webhook for Man Down: the show folder carrying the same number, told apart by its
    season poster, does not replace the movie's own folder."""
    _girl_taken_and_man_down(tmp_path)
    service = AssetUploadService(test_db)

    selected = service._select_local_assets_for_target(
        service._discover_local_assets(tmp_path), media_type="movie", title="Man Down", year=2015, tmdb_id=296523,
    )

    assert [Path(a["path"]).parent.name for a in selected] == ["Man Down (2015) {tmdb-296523}"]


def test_show_webhook_leaves_the_movies_folder_sharing_its_tmdb_number(test_db, tmp_path):
    """Show webhook for Girl Taken: the movie folder matching by the shared number is named like
    the movie in the index, so it is the movie's and stays out."""
    _girl_taken_and_man_down(tmp_path)
    service = AssetUploadService(test_db)

    selected = service._select_local_assets_for_target(
        service._discover_local_assets(tmp_path), media_type="show", title="Girl Taken", year=2026,
        tmdb_id=296523, tvdb_id=465411, index=_collision_index(),
    )

    assert sorted(Path(a["path"]).name for a in selected) == ["Season01.jpg", "poster.jpg"]
    assert {Path(a["path"]).parent.name for a in selected} == {"Girl Taken (2026) {tmdb-296523}"}


def test_movie_webhook_leaves_a_bare_show_folder_named_like_the_show(test_db, tmp_path):
    """A show folder holding only poster.jpg has nothing in its files saying show; being named like
    the show that owns the number in the index keeps it off the movie."""
    _girl_taken_and_man_down(tmp_path, season_poster=False)
    service = AssetUploadService(test_db)

    selected = service._select_local_assets_for_target(
        service._discover_local_assets(tmp_path), media_type="movie", title="Man Down", year=2015,
        tmdb_id=296523, index=_collision_index(),
    )

    assert [Path(a["path"]).parent.name for a in selected] == ["Man Down (2015) {tmdb-296523}"]


def test_full_run_bare_show_folder_goes_to_the_show_named_like_it(test_db, tmp_path):
    """Full run: both sections match the number, Radarr claims it, but the shows section holds the
    item named like the folder, so the poster goes to the show and the movie folder to the movie."""
    _girl_taken_and_man_down(tmp_path, season_poster=False)
    service = AssetUploadService(test_db)

    show = service._upload_asset(_main_poster(service, tmp_path, "Girl Taken"), _collision_index(),
                                 dry_run=True, arr_availability=_RADARR_KNOWS_THE_NUMBER)
    movie = service._upload_asset(_main_poster(service, tmp_path, "Man Down"), _collision_index(),
                                  dry_run=True, arr_availability=_RADARR_KNOWS_THE_NUMBER)

    assert (show.media_counts["shows"], show.media_counts["movies"]) == (1, 0)
    assert (movie.media_counts["movies"], movie.media_counts["shows"]) == (1, 0)


def test_movie_filter_never_sends_a_show_asset_to_a_movie(test_db):
    """An explicit movie filter (webhook) refuses a show's files: a folder with season posters, one
    carrying a {tvdb-} id, or one named like the show that owns the number."""
    service = AssetUploadService(test_db)
    show_assets = [
        {"path": "/a/Girl Taken (2026) {tmdb-296523}/poster.jpg", "asset_type": "main", "series_folder": True},
        {"path": "/a/Girl Taken (2026) {tmdb-296523} {tvdb-465411}/poster.jpg", "asset_type": "main"},
        {"path": "/a/Girl Taken (2026) {tmdb-296523}/poster.jpg", "asset_type": "main"},
    ]
    for asset in show_assets:
        assert service._resolve_target_media_type(
            {"media_key": "girltaken", "folder_year": 2026, **asset}, media_type_filter="movie",
            arr_availability=None, movies_raw=[_man_down()], shows_raw=[_girl_taken()], collections_raw=[],
        ) == (None, service.REASON_OTHER_ITEMS_FOLDER)
    movie_asset = {"media_key": "mandown", "folder_year": 2015, "asset_type": "main",
                   "path": "/a/Man Down (2015) {tmdb-296523}/poster.jpg"}
    assert service._resolve_target_media_type(
        movie_asset, media_type_filter="movie", arr_availability=None,
        movies_raw=[_man_down()], shows_raw=[_girl_taken()], collections_raw=[],
    ) == ("movie", None)


def test_series_filter_refuses_the_movies_folder(test_db):
    """An explicit series filter (webhook) refuses the folder named like the movie that owns the
    number, and still takes the show's own bare folder."""
    service = AssetUploadService(test_db)
    movie_asset = {"media_key": "mandown", "folder_year": 2015, "asset_type": "main",
                   "path": "/a/Man Down (2015) {tmdb-296523}/poster.jpg"}
    show_asset = {"media_key": "girltaken", "folder_year": 2026, "asset_type": "main",
                  "path": "/a/Girl Taken (2026) {tmdb-296523}/poster.jpg"}

    resolve = lambda asset: service._resolve_target_media_type(  # noqa: E731
        asset, media_type_filter="show", arr_availability=None,
        movies_raw=[_man_down()], shows_raw=[_girl_taken()], collections_raw=[],
    )

    assert resolve(movie_asset) == (None, service.REASON_OTHER_ITEMS_FOLDER)
    assert resolve(show_asset) == ("show", None)


def test_upload_asset_skips_the_movies_folder_on_a_show_target(test_db, tmp_path):
    """The movie folder reaching a show target anyway is skipped with its own reason, not uploaded."""
    _girl_taken_and_man_down(tmp_path)
    service = AssetUploadService(test_db)

    outcome = service._upload_asset(_main_poster(service, tmp_path, "Man Down"), _collision_index(),
                                    dry_run=True, media_type_filter="show")

    assert outcome.uploaded == 0 and outcome.media_counts.get("shows", 0) == 0
    assert outcome.skip_reason == "other_items_folder"


def test_folder_owner_needs_the_title_and_year_to_agree(test_db):
    """Same title with another year is not the folder's item; an item without a year matches on title."""
    service = AssetUploadService(test_db)
    folder = {"media_key": "hairspray", "folder_year": 1988}

    assert service._folder_owner(folder, [_FakePlexItem("movie", "Hairspray", 2007, "Movies")], []) is None
    assert service._folder_owner(folder, [_FakePlexItem("movie", "Hairspray", 1988, "Movies")], []) == "movie"
    assert service._folder_owner(folder, [], [_FakePlexItem("show", "Hairspray", None, "TV Shows")]) == "show"
    assert service._folder_owner(
        folder, [_FakePlexItem("movie", "Hairspray", 1988, "Movies")], [_FakePlexItem("show", "Hairspray", 1988, "TV Shows")]
    ) is None
