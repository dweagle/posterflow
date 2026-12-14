"""Media-server media source: arr-less installs pull movies/shows from Plex/Jellyfin
libraries (toggle auto-on without arrs), plus the Plex webhook receiver."""

import json
from datetime import datetime

from models.setting import upsert_setting
from services.asset_renamer import AssetRenamerService
from util.media_server.plex import PlexClient
from util.poster_settings import media_server_media_source_enabled


class FakeGuid:
    def __init__(self, guid_id):
        self.id = guid_id


class FakePart:
    def __init__(self, file):
        self.file = file


class FakeMedia:
    def __init__(self, file):
        self.parts = [FakePart(file)]


class FakeItem:
    def __init__(self, **attrs):
        for key, value in attrs.items():
            setattr(self, key, value)


class FakeSection:
    def __init__(self, key, title, section_type, items=None, seasons=None, locations=None):
        self.key = key
        self.title = title
        self.type = section_type
        self.items = items or []
        self.seasons = seasons or []
        self.locations = locations or []

    def all(self, includeGuids=None):
        return self.items

    def search(self, libtype=None, guid=None, title=None, container_start=0, maxresults=None, **kwargs):
        rows = list(self.seasons if libtype == "season" else self.items)[container_start:]
        return rows[:maxresults] if maxresults is not None else rows


class FakeLibrary:
    def __init__(self, sections):
        self._sections = sections

    def sections(self):
        return self._sections


class FakeServer:
    def __init__(self, sections):
        self.machineIdentifier = "machine1"
        self.friendlyName = "Test Plex"
        self.version = "1.41.0"
        self.library = FakeLibrary(sections)


def make_movie(rating_key, title, year, file, guids=(), extra_files=()):
    return FakeItem(
        ratingKey=rating_key,
        type="movie",
        title=title,
        year=year,
        guids=[FakeGuid(g) for g in guids],
        media=[FakeMedia(file)] + [FakeMedia(f) for f in extra_files],
        thumb=f"/library/metadata/{rating_key}/thumb/1",
        addedAt=datetime(2026, 1, 2, 3, 4, 5),
        originallyAvailableAt=datetime(year, 6, 1),
    )


def make_show(rating_key, title, year, location, guids=()):
    return FakeItem(
        ratingKey=rating_key,
        type="show",
        title=title,
        year=year,
        guids=[FakeGuid(g) for g in guids],
        locations=[location],
        addedAt=datetime(2026, 2, 3, 4, 5, 6),
        originallyAvailableAt=datetime(year, 9, 1),
    )


def make_season(show_rating_key, index, leaf_count):
    return FakeItem(
        ratingKey=show_rating_key * 100 + index,
        type="season",
        parentRatingKey=show_rating_key,
        index=index,
        leafCount=leaf_count,
    )


def default_sections():
    movies = FakeSection(1, "Movies", "movie", items=[
        make_movie(101, "Heat", 1995, "/data/movies/Heat (1995)/Heat.mkv",
                   guids=["tmdb://949", "imdb://tt0113277"]),
        make_movie(102, "No Guid Film", 2001, "/data/movies/No Guid Film (2001)/film.mkv"),
        make_movie(103, "Flat One", 2010, "/data/flat/Flat One.mkv", guids=["tmdb://111"]),
        make_movie(104, "Flat Two", 2011, "/data/flat/Flat Two.mkv", guids=["tmdb://222"]),
        # Split editions: two items whose files share one proper movie folder
        make_movie(105, "The Godfather", 1972,
                   "/data/movies/The Godfather (1972) {imdb-tt0068646}/The Godfather.mkv",
                   guids=["tmdb://238", "imdb://tt0068646"]),
        make_movie(106, "The Godfather", 1972,
                   "/data/movies/The Godfather (1972) {imdb-tt0068646}/The Godfather {edition-Final Cut}.mkv",
                   guids=["tmdb://238", "imdb://tt0068646"]),
    ], locations=["/data/movies", "/data/flat"])
    shows = FakeSection(2, "TV Shows", "show", items=[
        make_show(201, "The Wire", 2002, "/data/tv/The Wire (2002)",
                  guids=["tvdb://79126", "tmdb://1438", "imdb://tt0306414"]),
    ], seasons=[
        make_season(201, 1, 13),
        make_season(201, 0, 2),
        make_season(201, 2, 0),
    ])
    return [movies, shows]


def run_fetch(test_db, monkeypatch, sections, selected_libraries=None):
    import util.media_server as media_server_module

    client = PlexClient("http://plex.local", "token", server=FakeServer(sections))
    monkeypatch.setattr(media_server_module, "create_media_server_client", lambda instance: client)
    service = AssetRenamerService(test_db)
    media_dict = {"movies": [], "shows": [], "collections": []}
    service._fetch_media_server_media(
        {"name": "Plex", "url": "http://plex.local", "api_key": "token"},
        media_dict,
        selected_libraries=selected_libraries,
    )
    return service, media_dict


# ── effective-mode helper ────────────────────────────────────────────────


def test_media_source_defaults_on_without_arrs(test_db):
    assert media_server_media_source_enabled(test_db) is True


def test_media_source_defaults_off_with_configured_arr(test_db):
    upsert_setting(test_db, "sonarr_instances", json.dumps([{"name": "Sonarr", "url": "http://s", "api_key": "k"}]))
    test_db.commit()
    assert media_server_media_source_enabled(test_db) is False


def test_media_source_blank_arr_entries_do_not_count(test_db):
    upsert_setting(test_db, "radarr_instances", json.dumps([{"name": "Radarr", "url": "", "api_key": ""}]))
    test_db.commit()
    assert media_server_media_source_enabled(test_db) is True


def test_media_source_explicit_setting_wins(test_db):
    upsert_setting(test_db, "radarr_instances", json.dumps([{"name": "Radarr", "url": "http://r", "api_key": "k"}]))
    upsert_setting(test_db, "media_server_media_source", "true")
    test_db.commit()
    assert media_server_media_source_enabled(test_db) is True

    upsert_setting(test_db, "radarr_instances", json.dumps([]))
    upsert_setting(test_db, "media_server_media_source", "false")
    test_db.commit()
    assert media_server_media_source_enabled(test_db) is False


# ── _fetch_media_server_media mapping ────────────────────────────────────


def test_fetch_movie_mapping(test_db, monkeypatch):
    _, media_dict = run_fetch(test_db, monkeypatch, default_sections())
    heat = next(m for m in media_dict["movies"] if m["title"] == "Heat")
    assert heat["type"] == "movies"
    assert heat["year"] == 1995
    assert heat["tmdb_id"] == 949
    assert heat["imdb_id"] == "tt0113277"
    assert heat["folder"] == "Heat (1995)"
    assert heat["root_folder"] == "/data/movies"
    assert heat["status"] == "released"
    assert heat["has_file"] is True
    assert heat["monitored"] is True
    assert heat["instance"] == "Plex (Movies)"
    assert heat["source"] == "plex"
    assert heat["added"] == "2026-01-02T03:04:05"
    assert heat["release_date"] == "1995-06-01T00:00:00"
    assert heat["thumb_url"] == (
        "/api/posterflow/asset-upload/plex-thumb?instance=Plex&key=%2Flibrary%2Fmetadata%2F101%2Fthumb%2F1"
    )
    assert heat["normalized_title"]
    assert "alternate_titles" in heat and "normalized_alternate_titles" in heat


def test_fetch_carries_the_servers_original_title_as_an_alternate(test_db, monkeypatch):
    seven = make_movie(107, "Seven", 1995, "/data/movies/Se7en (1995) {imdb-tt0114369}/Se7en.mkv",
                       guids=["tmdb://807", "imdb://tt0114369"])
    seven.originalTitle = "Se7en"
    same = make_movie(108, "Heat", 1995, "/data/movies/Heat (1995)/Heat.mkv", guids=["tmdb://949"])
    same.originalTitle = "Heat"
    sections = [FakeSection(1, "Movies", "movie", items=[seven, same], locations=["/data/movies"])]
    _, media_dict = run_fetch(test_db, monkeypatch, sections)
    entry = next(m for m in media_dict["movies"] if m["title"] == "Seven")
    assert "Se7en" in entry["alternate_titles"]
    assert "se7en" in entry["normalized_alternate_titles"]
    # An original title equal to the title is not added a second time.
    heat = next(m for m in media_dict["movies"] if m["title"] == "Heat")
    assert heat["alternate_titles"].count("Heat") == 1


def test_fetch_warns_once_per_library_about_idless_items(test_db, monkeypatch):
    import services.asset_renamer as pr

    captured = []
    monkeypatch.setattr(pr, "log_warning", lambda tag, msg, **kw: captured.append(msg))
    run_fetch(test_db, monkeypatch, default_sections())
    # "No Guid Film" is the one Movies entry without any id; the header names it on the next line.
    headers = [i for i, m in enumerate(captured) if "carry no TMDB/TVDB/IMDb id" in m]
    assert [captured[i] for i in headers] == [
        "1 of 6 movies in 'Movies' (Plex) carry no TMDB/TVDB/IMDb id — they can only "
        "merge with other sources and match posters by title and year"
    ]
    assert captured[headers[0] + 1] == "    No Guid Film (2001)"


def test_idless_item_label_says_why_from_the_guid():
    from util.media_server.types import MediaServerItem, idless_item_label

    def label(guid, year=2026):
        return idless_item_label(MediaServerItem(item_id="1", item_type="movie", title="Film", year=year, guid=guid))

    assert label("local://138879") == "Film (2026) — not matched in Plex (local://138879)"
    assert label("plex://movie/6328b12f") == (
        "Film (2026) — matched in Plex without a TMDB/TVDB/IMDb id (plex://movie/6328b12f)"
    )
    assert label("com.plexapp.agents.none://abc") == "Film (2026) — legacy agent guid com.plexapp.agents.none://abc"
    assert label(None) == "Film (2026)"
    assert label(None, year=None) == "Film"


def test_dedupe_names_the_idless_twin_it_could_not_merge(test_db, monkeypatch):
    """A HAMA copy with no id and the Sonarr entry share title+year but can't merge; the log
    should say which side lacks the id instead of leaving a silent duplicate."""
    import services.asset_renamer as pr

    captured = []
    monkeypatch.setattr(pr, "log_warning", lambda tag, msg, **kw: captured.append(msg))
    service = AssetRenamerService(test_db)
    sonarr = {"title": "Attack on Titan", "year": 2013, "tvdb_id": 267440, "instance": "sonarr-anime", "seasons": [], "folder": "/tv/Attack on Titan (2013)"}
    plex = {"title": "Attack on Titan", "year": 2013, "tvdb_id": None, "instance": "plex (Anime)", "seasons": [], "folder": "Attack on Titan (2013)"}
    merged = service._merge_duplicate_series([sonarr, plex])
    assert len(merged) == 2
    assert captured == [
        "Kept 'Attack on Titan (2013)' from plex (Anime) as a separate item: it carries no TMDB/TVDB/IMDb id, "
        "so it can't merge with the sonarr-anime entry"
    ]

    captured.clear()
    radarr = {"title": "Heat", "year": 1995, "tmdb_id": 949, "instance": "radarr", "folder": "/movies/Heat (1995)"}
    plex_movie = {"title": "Heat", "year": 1995, "tmdb_id": None, "instance": "plex (Movies)", "folder": "Heat (1995)"}
    assert len(service._merge_duplicate_movies([radarr, plex_movie])) == 2
    assert captured and "from plex (Movies) as a separate item" in captured[0]

    # Two id-less copies merge by title+year as before and say nothing.
    captured.clear()
    a = {"title": "Heat", "year": 1995, "tmdb_id": None, "instance": "plex (Movies)", "folder": "Heat (1995)"}
    b = {"title": "Heat", "year": 1995, "tmdb_id": None, "instance": "Jellyfin (Movies)", "folder": "Heat (1995)"}
    assert len(service._merge_duplicate_movies([a, b])) == 1 and captured == []


def test_fetch_keeps_guidless_items(test_db, monkeypatch):
    _, media_dict = run_fetch(test_db, monkeypatch, default_sections())
    no_guid = next(m for m in media_dict["movies"] if m["title"] == "No Guid Film")
    assert no_guid["tmdb_id"] is None
    assert no_guid["imdb_id"] is None
    assert no_guid["folder"] == "No Guid Film (2001)"


def test_fetch_flat_layout_movies_fall_back_to_title_year_folder(test_db, monkeypatch):
    _, media_dict = run_fetch(test_db, monkeypatch, default_sections())
    flat_one = next(m for m in media_dict["movies"] if m["title"] == "Flat One")
    flat_two = next(m for m in media_dict["movies"] if m["title"] == "Flat Two")
    assert flat_one["folder"] == "Flat One (2010)"
    assert flat_two["folder"] == "Flat Two (2011)"
    assert flat_one["root_folder"] == "/data/flat"


def test_fetch_split_editions_sharing_a_folder_keep_the_folder_name(test_db, monkeypatch):
    """Split-edition/duplicate items share one proper movie folder; both must keep the
    real folder name (Kometa matches on it), not fall back to Title (Year) — only files
    directly in a library root are a flat layout."""
    _, media_dict = run_fetch(test_db, monkeypatch, default_sections())
    godfathers = [m for m in media_dict["movies"] if m["title"] == "The Godfather"]
    assert len(godfathers) == 2
    assert all(m["folder"] == "The Godfather (1972) {imdb-tt0068646}" for m in godfathers)
    assert all(m["root_folder"] == "/data/movies" for m in godfathers)


def test_fetch_multi_version_item_carries_extra_folders(test_db, monkeypatch):
    """One item whose versions live in differently named folders (Plex merges same-id
    files across folders) must expose every folder, so each gets an asset folder."""
    sections = [FakeSection(1, "Movies", "movie", items=[
        make_movie(301, "Gladiator", 2000,
                   "/data/movies/Gladiator (2000) {imdb-tt0172495}/Gladiator.mkv",
                   guids=["tmdb://98", "imdb://tt0172495"],
                   extra_files=["/data/movies/Gladiator (2000) {tmdb-98}/Gladiator-dupe.mkv"]),
    ], locations=["/data/movies"])]
    _, media_dict = run_fetch(test_db, monkeypatch, sections)
    glad = media_dict["movies"][0]
    assert glad["folder"] == "Gladiator (2000) {imdb-tt0172495}"
    assert glad["extra_folders"] == ["Gladiator (2000) {tmdb-98}"]


def test_merge_duplicate_items_union_folder_names(test_db):
    """Separate items for the same movie (Jellyfin split copies, or one per server) in
    differently named folders merge into one entry that keeps every folder name."""
    svc = AssetRenamerService(test_db)
    a = {"type": "movies", "title": "Gladiator", "year": 2000, "tmdb_id": 98,
         "folder": "Gladiator (2000) {imdb-tt0172495}", "instance": "Plex (Movies)"}
    b = {"type": "movies", "title": "Gladiator", "year": 2000, "tmdb_id": 98,
         "folder": "Gladiator (2000) {tmdb-98}", "instance": "Jellyfin (Movies)"}
    merged = svc._merge_duplicate_movies([a, b])
    assert len(merged) == 1
    assert merged[0]["folder"] == "Gladiator (2000) {imdb-tt0172495}"
    assert merged[0]["extra_folders"] == ["Gladiator (2000) {tmdb-98}"]


def test_matched_entries_carry_extra_folders(test_db, tmp_path):
    """Regression: match_assets_to_media rebuilds matched entries from the media item,
    and used to drop extra_folders — so the real pipeline only ever created ONE folder
    while the direct rename_files test passed."""
    from util.posters.index import build_search_index, create_new_empty_index
    from util.posters.match import match_assets_to_media

    asset = {"type": "movies", "title": "Gladiator", "year": 2000, "tmdb_id": 98,
             "imdb_id": None, "tvdb_id": None, "normalized_title": "gladiator",
             "files": [str(tmp_path / "Gladiator (2000) {tmdb-98}.jpg")]}
    index = create_new_empty_index()
    build_search_index(index, asset["title"], asset)

    media = {"movies": [{
        "type": "movies", "title": "Gladiator", "year": 2000, "tmdb_id": 98,
        "normalized_title": "gladiator", "alternate_titles": [],
        "folder": "Gladiator (2000) {imdb-tt0172495}",
        "extra_folders": ["Gladiator (2000) {tmdb-98}"],
    }], "shows": [], "collections": []}

    matched = match_assets_to_media(media, index, report_near_misses=False)
    assert matched["movies"][0]["extra_folders"] == ["Gladiator (2000) {tmdb-98}"]


def test_rename_files_places_into_every_folder_name(test_db, tmp_path):
    """An item with extra_folders gets its assets placed into each folder, so Kometa
    finds them for every copy."""
    src = tmp_path / "drive"
    src.mkdir()
    poster = src / "Gladiator (2000) {tmdb-98}.jpg"
    poster.write_bytes(b"poster-bytes")

    matched = {"collections": [], "shows": [], "movies": [{
        "type": "movies", "title": "Gladiator", "year": 2000, "tmdb_id": 98,
        "folder": "Gladiator (2000) {imdb-tt0172495}",
        "extra_folders": ["Gladiator (2000) {tmdb-98}"],
        "files": [str(poster)],
    }]}

    dest = tmp_path / "dest"
    dest.mkdir()
    svc = AssetRenamerService(test_db)
    svc.rename_files(matched, str(dest), action_type="copy", asset_folders=True, dry_run=False)

    assert (dest / "Gladiator (2000) {imdb-tt0172495}" / "poster.jpg").exists()
    assert (dest / "Gladiator (2000) {tmdb-98}" / "poster.jpg").exists()


def test_fetch_show_mapping(test_db, monkeypatch):
    _, media_dict = run_fetch(test_db, monkeypatch, default_sections())
    assert len(media_dict["shows"]) == 1
    wire = media_dict["shows"][0]
    assert wire["type"] == "shows"
    assert wire["tvdb_id"] == 79126
    assert wire["tmdb_id_ref"] == 1438
    assert "tmdb_id" not in wire
    assert wire["imdb_id"] == "tt0306414"
    assert wire["folder"] == "The Wire (2002)"
    assert wire["root_folder"] == "/data/tv"
    assert wire["status"] == "continuing"
    assert wire["has_episodes"] is True
    assert wire["instance"] == "Plex (TV Shows)"
    # Empty season 2 excluded; Specials (0) and season 1 kept, sorted
    assert [s["season_number"] for s in wire["seasons"]] == [0, 1]
    assert all(s["season_has_episodes"] and s["monitored"] for s in wire["seasons"])


def test_fetch_marks_virtual_seasons_as_having_no_episodes(test_db):
    """Jellyfin lists a placeholder season for unaired episodes with a child count; it must not
    read as a season that is missing a poster."""
    from core.logging import LogTags
    from util.media_server.types import MediaServerItem, MediaServerLibrary

    class Client:
        def get_library_items(self, key, item_types=None):
            return [MediaServerItem(item_id="show", item_type="show", title="Severance", year=2022,
                                    provider_ids={"tvdb": "371980"}, paths=["/tv/Severance (2022)"])]

        def get_library_seasons(self, key):
            return [
                MediaServerItem(item_id="s1", item_type="season", title="Season 1", index=1, parent_id="show", child_count=9),
                MediaServerItem(item_id="s2", item_type="season", title="Season 2", index=2, parent_id="show", child_count=10),
                MediaServerItem(item_id="s3", item_type="season", title="Season 3", index=3, parent_id="show", child_count=10, virtual=True),
            ]

    service = AssetRenamerService(test_db)
    media_dict = {"movies": [], "shows": [], "collections": []}
    library = MediaServerLibrary(key="1", title="Series", type="show", locations=["/tv"])
    service._add_media_server_library(Client(), library, "shows", media_dict, "Jellyfin", "jellyfin", LogTags.RENAMER)
    show = media_dict["shows"][0]
    assert {s["season_number"]: s["season_has_episodes"] for s in show["seasons"]} == {1: True, 2: True, 3: False}
    assert show["has_episodes"] is True


def test_fetch_respects_selected_libraries(test_db, monkeypatch):
    _, media_dict = run_fetch(test_db, monkeypatch, default_sections(), selected_libraries=["Plex:1"])
    assert media_dict["movies"]
    assert media_dict["shows"] == []


def test_fetch_connection_failure_marks_both_types(test_db, monkeypatch):
    import util.media_server as media_server_module

    monkeypatch.setattr(media_server_module, "create_media_server_client", lambda instance: None)
    service = AssetRenamerService(test_db)
    media_dict = {"movies": [], "shows": [], "collections": []}
    service._fetch_media_server_media({"name": "Plex", "url": "u", "api_key": "k"}, media_dict)
    assert service.media_fetch_failed_types == {"movies", "shows"}


def test_fetch_library_failure_marks_that_type(test_db, monkeypatch):
    import util.media_server as media_server_module

    sections = default_sections()

    def boom(**kwargs):
        raise RuntimeError("section listing failed")

    sections[1].search = boom
    client = PlexClient("http://plex.local", "token", server=FakeServer(sections))
    monkeypatch.setattr(media_server_module, "create_media_server_client", lambda instance: client)
    service = AssetRenamerService(test_db)
    media_dict = {"movies": [], "shows": [], "collections": []}
    service._fetch_media_server_media({"name": "Plex", "url": "u", "api_key": "k"}, media_dict)
    assert service.media_fetch_failed_types == {"shows"}
    assert media_dict["movies"]


def test_arr_items_win_duplicate_merge(test_db):
    service = AssetRenamerService(test_db)
    arr_movie = {"type": "movies", "title": "Heat", "year": 1995, "tmdb_id": 949,
                 "folder": "/arr/Heat (1995)", "instance": "Radarr"}
    plex_movie = {"type": "movies", "title": "Heat", "year": 1995, "tmdb_id": 949,
                  "folder": "Heat (1995)", "instance": "Plex (Movies)", "source": "plex"}
    merged = service._merge_duplicate_movies([arr_movie, plex_movie])
    assert len(merged) == 1
    assert merged[0]["folder"] == "/arr/Heat (1995)"
    assert merged[0]["instance"] == "Radarr & Plex (Movies)"


def test_get_media_skips_media_server_media_when_disabled(test_db, monkeypatch):
    import util.media_server as media_server_module

    upsert_setting(test_db, "plex_instances", json.dumps([{"name": "Plex", "url": "http://p", "api_key": "k"}]))
    upsert_setting(test_db, "media_server_media_source", "false")
    test_db.commit()
    client = PlexClient("http://plex.local", "token", server=FakeServer(default_sections()))
    monkeypatch.setattr(media_server_module, "create_media_server_client", lambda instance: client)
    media_dict = AssetRenamerService(test_db).get_media_from_instances()
    assert media_dict["movies"] == []
    assert media_dict["shows"] == []


def test_get_media_fetches_media_server_media_when_enabled(test_db, monkeypatch):
    import util.media_server as media_server_module

    upsert_setting(test_db, "plex_instances", json.dumps([{"name": "Plex", "url": "http://p", "api_key": "k"}]))
    test_db.commit()
    client = PlexClient("http://plex.local", "token", server=FakeServer(default_sections()))
    monkeypatch.setattr(media_server_module, "create_media_server_client", lambda instance: client)
    media_dict = AssetRenamerService(test_db).get_media_from_instances()
    # 6 fetched; the two Godfather edition items merge by tmdb id
    assert len(media_dict["movies"]) == 5
    assert len(media_dict["shows"]) == 1


def test_get_media_connects_once_per_instance(test_db, monkeypatch):
    import util.media_server as media_server_module

    upsert_setting(test_db, "plex_instances", json.dumps([{"name": "Plex", "url": "http://p", "api_key": "k"}]))
    test_db.commit()
    client = PlexClient("http://plex.local", "token", server=FakeServer(default_sections()))
    connects = []

    def factory(instance):
        connects.append(instance["name"])
        return client

    monkeypatch.setattr(media_server_module, "create_media_server_client", factory)
    media_dict = AssetRenamerService(test_db).get_media_from_instances()
    # Collections AND movies/shows come over the same client — one connect, not two
    assert connects == ["Plex"]
    assert media_dict["movies"] and media_dict["shows"]


# ── Plex webhook parsing + dedupe ────────────────────────────────────────


def _plex_payload(event="library.new", **metadata):
    return {
        "event": event,
        "Server": {"title": "Test Plex", "uuid": "machine1"},
        "Metadata": metadata,
    }


def test_parse_plex_webhook_ignores_non_library_new():
    from modules.upload import _parse_plex_webhook_payload

    parsed = _parse_plex_webhook_payload(_plex_payload(event="media.play", type="movie", ratingKey="1", title="X"))
    assert parsed["skip"] is True


def test_parse_plex_webhook_movie():
    from modules.upload import _parse_plex_webhook_payload

    parsed = _parse_plex_webhook_payload(
        _plex_payload(type="movie", ratingKey="101", title="Heat", year=1995)
    )
    assert parsed["media_type"] == "movie"
    assert parsed["source"] == "plex"
    assert parsed["plex_rating_key"] == "101"
    assert parsed["plex_server_uuid"] == "machine1"
    assert parsed["title"] == "Heat"
    assert parsed["year"] == 1995
    assert parsed["season_number"] is None


def test_parse_plex_webhook_episode_resolves_to_show():
    from modules.upload import _parse_plex_webhook_payload

    parsed = _parse_plex_webhook_payload(
        _plex_payload(
            type="episode", ratingKey="999", title="Ep 3",
            grandparentRatingKey="201", grandparentTitle="The Wire", parentIndex=2,
        )
    )
    assert parsed["media_type"] == "show"
    assert parsed["plex_rating_key"] == "201"
    assert parsed["title"] == "The Wire"
    assert parsed["season_number"] == 2


def test_parse_plex_webhook_season_resolves_to_show():
    from modules.upload import _parse_plex_webhook_payload

    parsed = _parse_plex_webhook_payload(
        _plex_payload(type="season", ratingKey="20102", parentRatingKey="201", parentTitle="The Wire", index=2)
    )
    assert parsed["plex_rating_key"] == "201"
    assert parsed["season_number"] == 2


def test_parse_plex_webhook_episode_names_its_episode():
    """The keys are the ones a Plex server sends."""
    from modules.upload import _parse_plex_webhook_payload

    def parsed(**metadata):
        return _parse_plex_webhook_payload(_plex_payload(**metadata))

    episode = {"type": "episode", "ratingKey": "5135", "parentRatingKey": "3498", "grandparentRatingKey": "3497",
               "grandparentTitle": "Lanterns", "parentTitle": "Season 1", "title": "The Weenie", "parentIndex": 1}
    assert parsed(**episode, index=4)["imported_episodes"] == [[1, 4]]
    assert parsed(**episode)["imported_episodes"] == []
    # Several new episodes of a show come as one message about the show; its own index is no episode.
    show = parsed(type="show", ratingKey="3497", title="Lanterns", year=2026, index=1, childCount=1, leafCount=6)
    assert show["imported_episodes"] == [] and show["season_number"] is None
    assert parsed(type="season", ratingKey="3498", parentRatingKey="3497", parentTitle="Lanterns", index=1)["imported_episodes"] == []


def test_parse_plex_webhook_missing_metadata_raises():
    import pytest
    from modules.upload import _parse_plex_webhook_payload

    with pytest.raises(ValueError):
        _parse_plex_webhook_payload({"event": "library.new"})


def test_plex_episode_webhooks_dedupe_to_one_event(test_db):
    from modules.upload import _is_duplicate_webhook_event, _parse_plex_webhook_payload

    first = _parse_plex_webhook_payload(
        _plex_payload(type="episode", ratingKey="901", grandparentRatingKey="201",
                      grandparentTitle="The Wire", parentIndex=1)
    )
    second = _parse_plex_webhook_payload(
        _plex_payload(type="episode", ratingKey="902", grandparentRatingKey="201",
                      grandparentTitle="The Wire", parentIndex=1)
    )
    assert _is_duplicate_webhook_event(test_db, first) is False
    assert _is_duplicate_webhook_event(test_db, second) is True


def test_plex_webhook_route_queues_job(client, test_db, monkeypatch):
    submitted = []
    monkeypatch.setattr("api.asset_upload.job_queue.submit", lambda *a, **k: submitted.append(a))

    response = client.post(
        "/api/posterflow/asset-upload/webhook/plex",
        data={"payload": json.dumps(_plex_payload(type="movie", ratingKey="101", title="Heat", year=1995))},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["success"] is True
    assert body["queued"] is True
    assert submitted


def test_plex_webhook_route_skips_play_events(client, test_db, monkeypatch):
    submitted = []
    monkeypatch.setattr("api.asset_upload.job_queue.submit", lambda *a, **k: submitted.append(a))

    response = client.post(
        "/api/posterflow/asset-upload/webhook/plex",
        data={"payload": json.dumps(_plex_payload(event="media.play", type="movie", ratingKey="101", title="Heat"))},
    )
    assert response.status_code == 200
    assert response.json()["queued"] is False
    assert not submitted


def test_plex_webhook_route_rejects_bad_json(client, test_db):
    response = client.post(
        "/api/posterflow/asset-upload/webhook/plex",
        data={"payload": "not json"},
    )
    assert response.status_code == 400

# ── Jellyfin webhook parsing + resolution ────────────────────────────────


def _jellyfin_payload(notification="ItemAdded", **fields):
    return {
        "NotificationType": notification,
        "ServerId": "jf-server-1",
        "ServerName": "Test Jellyfin",
        **fields,
    }


def test_parse_jellyfin_webhook_ignores_other_notification_types():
    from modules.upload import _parse_jellyfin_webhook_payload

    parsed = _parse_jellyfin_webhook_payload(
        _jellyfin_payload(notification="PlaybackStart", ItemType="Movie", ItemId="a1", Name="Heat")
    )
    assert parsed["skip"] is True


def test_parse_jellyfin_webhook_movie_takes_payload_ids():
    from modules.upload import _parse_jellyfin_webhook_payload

    parsed = _parse_jellyfin_webhook_payload(
        _jellyfin_payload(
            ItemType="Movie", ItemId="a1", Name="Heat", Year="1995",
            Provider_tmdb="949", Provider_imdb="tt0113277",
        )
    )
    assert parsed["media_type"] == "movie"
    assert parsed["source"] == "jellyfin"
    assert parsed["plex_rating_key"] == "a1"
    assert parsed["plex_server_uuid"] == "jf-server-1"
    assert parsed["tmdb_id"] == 949
    assert parsed["imdb_id"] == "tt0113277"
    assert parsed["year"] == 1995


def test_parse_jellyfin_webhook_series_takes_tvdb():
    from modules.upload import _parse_jellyfin_webhook_payload

    parsed = _parse_jellyfin_webhook_payload(
        _jellyfin_payload(ItemType="Series", ItemId="s1", Name="The Wire", Year="2002", Provider_tvdb="79126")
    )
    assert parsed["media_type"] == "show"
    assert parsed["tvdb_id"] == 79126
    assert parsed["plex_rating_key"] == "s1"


def test_parse_jellyfin_webhook_episode_resolves_to_series_and_drops_item_ids():
    from modules.upload import _parse_jellyfin_webhook_payload

    parsed = _parse_jellyfin_webhook_payload(
        _jellyfin_payload(
            ItemType="Episode", ItemId="e1", Name="Ep 3", SeriesId="s1",
            SeriesName="The Wire", SeasonNumber="2",
            # Episode-level provider ids are episode-namespace — must NOT be used
            Provider_tvdb="5555555", Provider_tmdb="777",
        )
    )
    assert parsed["media_type"] == "show"
    assert parsed["plex_rating_key"] == "s1"
    assert parsed["title"] == "The Wire"
    assert parsed["season_number"] == 2
    assert parsed["tvdb_id"] is None
    assert parsed["tmdb_id"] is None


def test_parse_jellyfin_webhook_episode_names_its_episodes():
    from modules.upload import _parse_jellyfin_webhook_payload

    def parsed(**fields):
        return _parse_jellyfin_webhook_payload(_jellyfin_payload(SeriesId="s1", SeriesName="The Wire", SeasonNumber=2, **fields))

    assert parsed(ItemType="Episode", ItemId="e3", EpisodeNumber=3)["imported_episodes"] == [[2, 3]]
    assert parsed(ItemType="Episode", ItemId="e3", EpisodeNumber="3", EpisodeNumberEnd="4")["imported_episodes"] == [[2, 3], [2, 4]]
    assert parsed(ItemType="Episode", ItemId="e3")["imported_episodes"] == []   # a template without the number
    assert parsed(ItemType="Season", ItemId="sea2")["imported_episodes"] == []


def test_parse_jellyfin_webhook_season_without_seriesid_keeps_item_id():
    from modules.upload import _parse_jellyfin_webhook_payload

    parsed = _parse_jellyfin_webhook_payload(
        _jellyfin_payload(ItemType="Season", ItemId="sea2", SeriesName="The Wire", SeasonNumber="2")
    )
    assert parsed["plex_rating_key"] == "sea2"
    assert parsed["season_number"] == 2


def test_parse_jellyfin_webhook_missing_title_raises():
    import pytest
    from modules.upload import _parse_jellyfin_webhook_payload

    with pytest.raises(ValueError):
        _parse_jellyfin_webhook_payload(_jellyfin_payload(ItemType="Movie", ItemId="a1"))


def test_jellyfin_episode_webhooks_dedupe_to_one_event(test_db):
    from modules.upload import _is_duplicate_webhook_event, _parse_jellyfin_webhook_payload

    first = _parse_jellyfin_webhook_payload(
        _jellyfin_payload(ItemType="Episode", ItemId="e1", SeriesId="s1", SeriesName="The Wire", SeasonNumber="1")
    )
    second = _parse_jellyfin_webhook_payload(
        _jellyfin_payload(ItemType="Episode", ItemId="e2", SeriesId="s1", SeriesName="The Wire", SeasonNumber="1")
    )
    assert _is_duplicate_webhook_event(test_db, first) is False
    assert _is_duplicate_webhook_event(test_db, second) is True


class _ResolverFakeClient:
    def __init__(self, items):
        self.server_id = "jf-server-1"
        self.items = items

    def get_item(self, item_id):
        return self.items.get(str(item_id))


def _resolver_setup(test_db, monkeypatch, items):
    import util.media_server as media_server_module

    upsert_setting(test_db, "plex_instances", json.dumps([
        {"name": "Jelly", "url": "http://j", "api_key": "k", "type": "jellyfin"},
    ]))
    test_db.commit()
    client = _ResolverFakeClient(items)
    monkeypatch.setattr(media_server_module, "create_media_server_client", lambda instance: client)


def test_resolve_jellyfin_ids_noop_when_payload_has_ids(test_db):
    from modules.upload import _resolve_jellyfin_webhook_ids

    parsed = {"media_type": "movie", "tmdb_id": 949, "plex_rating_key": "a1"}
    assert _resolve_jellyfin_webhook_ids(test_db, parsed) is None


def test_resolve_jellyfin_ids_walks_season_to_series(test_db, monkeypatch):
    from modules.upload import _resolve_jellyfin_webhook_ids
    from util.media_server.types import MediaServerItem

    series = MediaServerItem(item_id="s1", item_type="show", title="The Wire", year=2002,
                             provider_ids={"tvdb": "79126", "imdb": "tt0306414"})
    season = MediaServerItem(item_id="sea2", item_type="season", title="Season 2", parent_id="s1")
    _resolver_setup(test_db, monkeypatch, {"s1": series, "sea2": season})

    parsed = {"media_type": "show", "title": "The Wire", "year": None,
              "plex_rating_key": "sea2", "plex_server_uuid": "jf-server-1"}
    assert _resolve_jellyfin_webhook_ids(test_db, parsed) is None
    assert parsed["tvdb_id"] == 79126
    assert parsed["imdb_id"] == "tt0306414"
    assert parsed["plex_rating_key"] == "s1"
    assert parsed["year"] == 2002


def test_resolve_jellyfin_ids_reports_missing_item(test_db, monkeypatch):
    from modules.upload import _resolve_jellyfin_webhook_ids

    _resolver_setup(test_db, monkeypatch, {})
    parsed = {"media_type": "movie", "plex_rating_key": "ghost", "plex_server_uuid": "jf-server-1"}
    error = _resolve_jellyfin_webhook_ids(test_db, parsed)
    assert error and "not found" in error


def test_jellyfin_webhook_route_queues_job(client, test_db, monkeypatch):
    submitted = []
    monkeypatch.setattr("api.asset_upload.job_queue.submit", lambda *a, **k: submitted.append(a))

    response = client.post(
        "/api/posterflow/asset-upload/webhook/jellyfin",
        content=json.dumps(_jellyfin_payload(ItemType="Movie", ItemId="a1", Name="Heat", Year="1995", Provider_tmdb="949")),
    )
    assert response.status_code == 200
    body = response.json()
    assert body["success"] is True
    assert body["queued"] is True
    assert submitted


def test_jellyfin_webhook_route_skips_other_events(client, test_db, monkeypatch):
    submitted = []
    monkeypatch.setattr("api.asset_upload.job_queue.submit", lambda *a, **k: submitted.append(a))

    response = client.post(
        "/api/posterflow/asset-upload/webhook/jellyfin",
        content=json.dumps(_jellyfin_payload(notification="PlaybackStart", ItemType="Movie", ItemId="a1", Name="Heat")),
    )
    assert response.status_code == 200
    assert response.json()["queued"] is False
    assert not submitted


def test_jellyfin_webhook_route_rejects_bad_json(client, test_db):
    response = client.post(
        "/api/posterflow/asset-upload/webhook/jellyfin",
        content="not json",
    )
    assert response.status_code == 400


def test_resolve_jellyfin_ids_skips_unconfigured_server(test_db, monkeypatch):
    from modules.upload import _resolve_jellyfin_webhook_ids

    _resolver_setup(test_db, monkeypatch, {})
    parsed = {"media_type": "movie", "plex_rating_key": "m1", "plex_server_uuid": "some-other-server"}
    assert _resolve_jellyfin_webhook_ids(test_db, parsed) is None
    assert parsed["_unconfigured_server"] is True


# ── Tofa webhook parsing + resolution ────────────────────────────────────


def _tofa_payload(event="movie.imported", **data):
    return {
        "event": event, "event_id": "e1", "occurred_at": "2026-12-06T04:23:30+00:00", "version": 2,
        "server": {"id": "tofa-server-1", "name": "Dadflix"}, "data": data,
    }


def test_parse_tofa_webhook_movie_takes_the_payload_tmdb_id():
    from modules.upload import _parse_tofa_webhook_payload

    parsed = _parse_tofa_webhook_payload(_tofa_payload(
        library_id="lib-m", library_name="Movies", media_id="m1", title="Dune: Part Two", tmdb_id=693134, type="movie", year=2024,
    ))
    assert parsed["source"] == "tofa" and parsed["media_type"] == "movie" and parsed["event_type"] == "movie.imported"
    assert parsed["title"] == "Dune: Part Two" and parsed["year"] == 2024 and parsed["tmdb_id"] == 693134
    assert parsed["plex_rating_key"] == "m1" and parsed["plex_server_uuid"] == "tofa-server-1"
    assert parsed["instance_name"] == "Dadflix" and parsed["season_number"] is None and parsed["imported_episodes"] == []


def test_parse_tofa_webhook_names_every_episode_of_the_message():
    """A show's TMDB id is left out (series are keyed on tvdb); a two-episode file names both."""
    from modules.upload import _parse_tofa_webhook_payload

    episodes = [{"season": 2, "episode": 5, "episode_end": None, "title": "Chikhai Bardo"}, {"season": 2, "episode": 6, "episode_end": 7}]
    parsed = _parse_tofa_webhook_payload(_tofa_payload("episode.imported", media_id="s1", title="Severance", tmdb_id=95396, type="show", episodes=episodes))
    assert parsed["media_type"] == "show" and parsed["tmdb_id"] is None and parsed["tvdb_id"] is None
    assert parsed["season_number"] == 2 and parsed["imported_episodes"] == [[2, 5], [2, 6], [2, 7]]
    assert parsed["plex_rating_key"] == "s1"

    two_seasons = [{"season": 1, "episode": 9}, {"season": 2, "episode": 1}]
    parsed = _parse_tofa_webhook_payload(_tofa_payload("episode.imported", media_id="s1", title="Severance", episodes=two_seasons))
    assert parsed["season_number"] is None and parsed["imported_episodes"] == [[1, 9], [2, 1]]  # the whole show


def test_parse_tofa_webhook_skips_what_names_no_single_title():
    from modules.upload import _parse_tofa_webhook_payload

    test = _parse_tofa_webhook_payload(_tofa_payload("test", message="Test notification from your tofa server."))
    sample = _parse_tofa_webhook_payload(_tofa_payload("movie.imported", sample=True))
    assert test["skip"] and sample["skip"] and test["stat"] == sample["stat"] == "skipped_test"
    library = _parse_tofa_webhook_payload(_tofa_payload("episode.imported", bulk=True, episodes=1284, titles=63, type="show"))
    digest = _parse_tofa_webhook_payload(_tofa_payload("movie.imported", digest=True, items=[{"title": "Heat"}]))
    other = _parse_tofa_webhook_payload(_tofa_payload("playback.started", media_id="m1", title="Heat"))
    assert all(p["skip"] and p["stat"] == "skipped_ignored" for p in (library, digest, other))
    assert "library import" in library["reason"] and "playback.started" in other["reason"]


def test_parse_tofa_webhook_missing_title_raises():
    import pytest
    from modules.upload import _parse_tofa_webhook_payload

    with pytest.raises(ValueError):
        _parse_tofa_webhook_payload(_tofa_payload("movie.imported", media_id="m1"))
    with pytest.raises(ValueError):
        _parse_tofa_webhook_payload(_tofa_payload("movie.imported", title="Heat"))


def _tofa_resolver_setup(test_db, monkeypatch, items):
    import util.media_server as media_server_module

    upsert_setting(test_db, "plex_instances", json.dumps([
        {"name": "Jelly", "url": "http://j", "api_key": "k", "type": "jellyfin"},
        {"name": "Tofa", "url": "http://t", "api_key": "k", "type": "tofa"},
    ]))
    test_db.commit()
    asked = []

    def create(instance):
        asked.append(instance["name"])
        client = _ResolverFakeClient(items)
        client.server_id = "tofa-server-1"
        return client

    monkeypatch.setattr(media_server_module, "create_media_server_client", create)
    return asked


def test_resolve_tofa_ids_reads_the_shows_tvdb_from_the_tofa_server(test_db, monkeypatch):
    from modules.upload import _parse_tofa_webhook_payload, _resolve_tofa_webhook_ids
    from util.media_server.types import MediaServerItem

    show = MediaServerItem(item_id="s1", item_type="show", title="Severance", year=2022,
                           provider_ids={"tmdb": "95396", "tvdb": "371980", "imdb": "tt11280740"})
    asked = _tofa_resolver_setup(test_db, monkeypatch, {"s1": show})
    parsed = _parse_tofa_webhook_payload(_tofa_payload("episode.imported", media_id="s1", title="Severance", tmdb_id=95396,
                                                       episodes=[{"season": 2, "episode": 5}]))
    assert _resolve_tofa_webhook_ids(test_db, parsed) is None
    assert parsed["tvdb_id"] == 371980 and parsed["imdb_id"] == "tt11280740" and parsed["tmdb_id"] is None and parsed["year"] == 2022
    assert asked == ["Tofa"]  # the Jellyfin server is not asked about a Tofa id


def test_resolve_tofa_ids_skips_unconfigured_server_and_reports_a_missing_title(test_db, monkeypatch):
    from modules.upload import _resolve_tofa_webhook_ids

    _tofa_resolver_setup(test_db, monkeypatch, {})
    elsewhere = {"media_type": "show", "plex_rating_key": "s1", "plex_server_uuid": "another-tofa"}
    assert _resolve_tofa_webhook_ids(test_db, elsewhere) is None and elsewhere["_unconfigured_server"] is True
    gone = {"media_type": "show", "plex_rating_key": "ghost", "plex_server_uuid": "tofa-server-1"}
    assert "not found on any configured Tofa server" in _resolve_tofa_webhook_ids(test_db, gone)


def test_tofa_webhook_route_queues_a_job_and_counts_a_test(client, test_db, monkeypatch):
    submitted = []
    monkeypatch.setattr("api.asset_upload.job_queue.submit", lambda *a, **k: submitted.append(a))

    response = client.post(
        "/api/posterflow/asset-upload/webhook/tofa",
        content=json.dumps(_tofa_payload(media_id="m1", title="Heat", tmdb_id=949, type="movie", year=1995)),
    )
    assert response.status_code == 200 and response.json()["queued"] is True
    assert submitted and submitted[0][3]["source"] == "tofa" and submitted[0][3]["tmdb_id"] == 949

    response = client.post("/api/posterflow/asset-upload/webhook/tofa", content=json.dumps(_tofa_payload("test", message="hi")))
    assert response.status_code == 200 and response.json()["queued"] is False and len(submitted) == 1
    stats = client.get("/api/posterflow/asset-upload/webhook-stats").json()
    assert stats["skipped_test"] == 1 and stats["queued"] == 1

    assert client.post("/api/posterflow/asset-upload/webhook/tofa", content="{{title}} landed").status_code == 400


def test_tofa_webhook_route_takes_the_token_when_a_password_is_set(client, test_db, monkeypatch):
    """Tofa cannot send the app password: the path is let through and the address carries the token."""
    from core.auth import get_or_create_webhook_token, invalidate_auth_cache, set_password

    submitted = []
    monkeypatch.setattr("api.asset_upload.job_queue.submit", lambda *a, **k: submitted.append(a))
    set_password(test_db, "hunter2")
    token = get_or_create_webhook_token(test_db)
    test_db.commit()
    invalidate_auth_cache()
    body = json.dumps(_tofa_payload(media_id="m1", title="Heat", tmdb_id=949, type="movie", year=1995))
    try:
        assert client.post("/api/posterflow/asset-upload/webhook/tofa", content=body).status_code == 401
        assert not submitted
        assert client.post(f"/api/posterflow/asset-upload/webhook/tofa?token={token}", content=body).status_code == 200
        assert submitted
    finally:
        set_password(test_db, "")
        test_db.commit()
        invalidate_auth_cache()


def test_resolve_plex_ids_skips_unconfigured_server(test_db, monkeypatch):
    import util.media_server as media_server_module
    from modules.upload import _resolve_plex_webhook_ids
    from util.media_server.types import MediaServerInfo

    class _PlexResolverFake:
        server_id = "plex-uuid-1"

        def get_server_info(self):
            return MediaServerInfo(server_id="plex-uuid-1", name="P", version="1")

        def item_is_loading(self, item_id):
            return False

        def get_item(self, item_id):
            return None

    upsert_setting(test_db, "plex_instances", json.dumps([
        {"name": "Plex", "url": "http://p", "api_key": "k"},
    ]))
    test_db.commit()
    monkeypatch.setattr(media_server_module, "create_media_server_client", lambda instance: _PlexResolverFake())

    parsed = {"media_type": "movie", "plex_rating_key": "101", "plex_server_uuid": "someone-elses-server"}
    assert _resolve_plex_webhook_ids(test_db, parsed) is None
    assert parsed["_unconfigured_server"] is True


def test_resolve_plex_ids_still_errors_when_uuid_matches_but_item_missing(test_db, monkeypatch):
    import util.media_server as media_server_module
    from modules.upload import _resolve_plex_webhook_ids
    from util.media_server.types import MediaServerInfo

    class _PlexResolverFake:
        server_id = "plex-uuid-1"

        def get_server_info(self):
            return MediaServerInfo(server_id="plex-uuid-1", name="P", version="1")

        def item_is_loading(self, item_id):
            return False

        def get_item(self, item_id):
            return None

    upsert_setting(test_db, "plex_instances", json.dumps([
        {"name": "Plex", "url": "http://p", "api_key": "k"},
    ]))
    test_db.commit()
    monkeypatch.setattr(media_server_module, "create_media_server_client", lambda instance: _PlexResolverFake())

    parsed = {"media_type": "movie", "plex_rating_key": "101", "plex_server_uuid": "plex-uuid-1"}
    error = _resolve_plex_webhook_ids(test_db, parsed)
    assert error and "not found" in error
    assert "_unconfigured_server" not in parsed


# ── arr fetch failures ───────────────────────────────────────────────────


class _ArrClient:
    def __init__(self, media):
        self.connect_status = True
        self._media = media

    def get_parsed_media(self, include_unmonitored=True):
        return list(self._media)


def _configure_arrs(test_db):
    upsert_setting(test_db, "radarr_instances", json.dumps([{"name": "Radarr", "url": "http://r", "api_key": "k"}]))
    upsert_setting(test_db, "sonarr_instances", json.dumps([{"name": "Sonarr", "url": "http://s", "api_key": "k"}]))
    test_db.commit()


def test_unreachable_arr_marks_its_type_failed(test_db, monkeypatch):
    import services.asset_renamer as renamer_module

    _configure_arrs(test_db)
    movie = {"type": "movie", "title": "Heat", "year": 1995, "tmdb_id": 949, "normalized_title": "heat"}
    monkeypatch.setattr(
        renamer_module,
        "create_arr_client",
        lambda url, key, arr_type, logger: _ArrClient([movie]) if arr_type == "radarr" else None,
    )
    service = AssetRenamerService(test_db)
    media_dict = service.get_media_from_instances()
    assert [m["title"] for m in media_dict["movies"]] == ["Heat"]
    assert media_dict["movies"][0]["instance"] == "Radarr"
    assert media_dict["shows"] == []
    # Sonarr down: series stays protected from cleanup even though the fetch "succeeded" overall
    assert service.media_fetch_failed_types == {"shows"}


def test_arr_returning_nothing_marks_its_type_failed(test_db, monkeypatch):
    import services.asset_renamer as renamer_module

    _configure_arrs(test_db)
    monkeypatch.setattr(renamer_module, "create_arr_client", lambda url, key, arr_type, logger: _ArrClient([]))
    service = AssetRenamerService(test_db)
    service.get_media_from_instances()
    assert service.media_fetch_failed_types == {"movies", "shows"}


def test_arr_exception_marks_its_type_failed(test_db, monkeypatch):
    import services.asset_renamer as renamer_module

    _configure_arrs(test_db)

    def boom(url, key, arr_type, logger):
        raise RuntimeError("dns failure")

    monkeypatch.setattr(renamer_module, "create_arr_client", boom)
    service = AssetRenamerService(test_db)
    service.get_media_from_instances()
    assert service.media_fetch_failed_types == {"movies", "shows"}


def test_resolve_plex_ids_never_fetches_an_item_plex_is_still_loading(test_db, monkeypatch):
    import util.media_server as media_server_module
    from modules.upload import _resolve_plex_webhook_ids
    from util.media_server.types import MediaServerInfo, MediaServerItem

    fetched = []

    class _PlexResolverFake:
        server_id = "plex-uuid-1"
        loading = True

        def get_server_info(self):
            return MediaServerInfo(server_id="plex-uuid-1", name="P", version="1")

        def item_is_loading(self, item_id):
            return self.loading

        def get_item(self, item_id):
            fetched.append(item_id)
            return MediaServerItem(item_id="101", item_type="movie", title="Heat", year=1995,
                                   provider_ids={"tmdb": "949", "imdb": "tt0113277"})

    plex = _PlexResolverFake()
    upsert_setting(test_db, "plex_instances", json.dumps([{"name": "Plex", "url": "http://p", "api_key": "k"}]))
    test_db.commit()
    monkeypatch.setattr(media_server_module, "create_media_server_client", lambda instance: plex)

    parsed = {"media_type": "movie", "title": "Heat", "plex_rating_key": "101", "plex_server_uuid": "plex-uuid-1"}
    assert _resolve_plex_webhook_ids(test_db, parsed) is None
    assert fetched == [] and parsed.pop("_plex_ids_pending") is True and parsed.get("tmdb_id") is None

    plex.loading = False  # what the job's next attempt finds
    assert _resolve_plex_webhook_ids(test_db, parsed) is None
    assert fetched == ["101"] and (parsed["tmdb_id"], parsed["imdb_id"], parsed["year"]) == (949, "tt0113277", 1995)
    assert "_plex_ids_pending" not in parsed


# ── a server that does not answer for its collections ───────────────────────

class _CollectionsClient:
    """A media server whose collections are its own, not a library's (Jellyfin box sets)."""

    def __init__(self, titles=(), error=None, give_up=False):
        self.titles, self.error, self.give_up, self.failed_requests = titles, error, give_up, 0

    def supports(self, capability):
        return False

    def get_collections(self, library_key=None):
        from util.media_server.types import MediaServerItem

        if self.error:
            raise self.error
        if self.give_up:
            self.failed_requests += 1  # the request was given up on: an empty listing, not an answer
            return []
        return [MediaServerItem(item_id=str(n), item_type="collection", title=title) for n, title in enumerate(self.titles)]


def test_a_librarys_collection_carries_the_language_of_the_library_it_was_listed_under(test_db):
    """Plex keys a collection to its library's uuid, which names no language."""
    from util.media_server.types import CAP_PER_LIBRARY_COLLECTIONS, MediaServerItem, MediaServerLibrary

    class PerLibrary:
        failed_requests = 0
        languages = {"1": "en-US", "3": "de-DE"}

        def supports(self, capability):
            return capability == CAP_PER_LIBRARY_COLLECTIONS

        def get_libraries(self):
            return [MediaServerLibrary(key=key, title=f"Library {key}", type="movie", language=language) for key, language in self.languages.items()]

        def library_language(self, library_key):
            return self.languages.get(library_key, "")

        def get_collections(self, library_key=None):
            title = {"1": "The Godfather Collection", "3": "Der Pate Filmreihe"}[library_key]
            return [MediaServerItem(item_id=library_key, item_type="collection", title=title, library_key=f"server:uuid-of-{library_key}")]

        def get_collection_items(self, collection):
            self.listed.append(collection.item_id)
            return [MediaServerItem(item_id="10", item_type="movie", title="The Godfather", provider_ids={"tmdb": "238"}),
                    MediaServerItem(item_id="11", item_type="movie", title="The Godfather Part II", provider_ids={"tmdb": "240", "imdb": "tt0071562"}),
                    MediaServerItem(item_id="12", item_type="movie", title="A home movie"),
                    MediaServerItem(item_id="13", item_type="show", title="The Offer", provider_ids={"tmdb": "117821"})]

    client = PerLibrary()
    client.listed = []
    media_dict = {"movies": [], "shows": [], "collections": []}
    service = AssetRenamerService(test_db)
    service._fetch_media_server_collections({"name": "Plex", "url": "http://p", "api_key": "k"}, media_dict, client=client)

    assert [(c["server_title"], c["language"], c["instance"]) for c in media_dict["collections"]] == [
        ("The Godfather Collection", "en-US", "Plex (Library 1)"),
        ("Der Pate Filmreihe", "de-DE", "Plex (Library 3)"),
    ]
    # Each one's movies can be asked for, and are not until a lookup needs them
    assert client.listed == []
    german = media_dict["collections"][1]
    assert service._collection_movies[(german["instance"], german["normalized_title"])]() == {238, 240}
    assert client.listed == ["3"]


def _collection_servers(test_db, monkeypatch, clients, instances=None):
    """Run the media fetch with the arrs out of the picture: only collections are asked for."""
    import util.media_server as media_server_module

    instances = instances or [{"name": name, "url": f"http://{name.lower()}", "api_key": "k", "type": "jellyfin"} for name in clients]
    upsert_setting(test_db, "plex_instances", json.dumps(instances))
    upsert_setting(test_db, "media_server_media_source", "false")
    test_db.commit()
    monkeypatch.setattr(media_server_module, "create_media_server_client", lambda instance: clients.get(instance["name"]))
    service = AssetRenamerService(test_db)
    media_dict = service.get_media_from_instances()
    return service, [c["title"] for c in media_dict["collections"]]


def test_all_servers_answering_leaves_collections_open_to_cleanup(test_db, monkeypatch):
    service, titles = _collection_servers(test_db, monkeypatch, {"Jelly": _CollectionsClient(["Marvel"]), "Den": _CollectionsClient(["Moana Collection"])})
    assert titles == ["Marvel", "Moana Collection"] and service.media_fetch_failed_types == set()


def test_unreachable_server_protects_collection_folders(test_db, monkeypatch):
    """Its collections are unknown, not gone: with another server still listing some, cleanup
    would otherwise remove every folder of the one that is down."""
    service, titles = _collection_servers(test_db, monkeypatch, {"Jelly": _CollectionsClient(["Marvel"]), "Den": None})
    assert titles == ["Marvel"] and service.media_fetch_failed_types == {"collections"}


def test_collection_listing_that_fails_protects_collection_folders(test_db, monkeypatch):
    service, titles = _collection_servers(test_db, monkeypatch, {"Jelly": _CollectionsClient(["Marvel"]), "Den": _CollectionsClient(error=RuntimeError("timed out"))})
    assert titles == ["Marvel"] and service.media_fetch_failed_types == {"collections"}

    service, titles = _collection_servers(test_db, monkeypatch, {"Jelly": _CollectionsClient(["Marvel"]), "Den": _CollectionsClient(give_up=True)})
    assert titles == ["Marvel"] and service.media_fetch_failed_types == {"collections"}


def test_empty_server_card_is_not_a_server_that_did_not_answer(test_db, monkeypatch):
    blank = [{"name": "Jelly", "url": "http://jelly", "api_key": "k", "type": "jellyfin"}, {"name": "Plex", "url": "", "api_key": ""}]
    service, titles = _collection_servers(test_db, monkeypatch, {"Jelly": _CollectionsClient(["Marvel"])}, instances=blank)
    assert titles == ["Marvel"] and service.media_fetch_failed_types == set()
