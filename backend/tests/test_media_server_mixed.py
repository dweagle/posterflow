"""Phase-3 coverage: jellyfin instances flow through the upload service's
instance parsing, client routing, index building, and capability gating."""

import json

import pytest

from models.setting import Setting
from services.asset_upload import AssetUploadService
from util.media_server.client import MediaServerClient
from util.media_server.types import (
    CAP_SQUAREART,
    IMAGE_KIND_POSTER,
    IMAGE_KIND_SQUAREART,
    MediaServerInfo,
    MediaServerItem,
    MediaServerLibrary,
)


class _FakeJellyfinClient(MediaServerClient):
    server_type = "jellyfin"
    capabilities = frozenset()

    def __init__(self, url, api_key, logger=None, app_version=""):
        super().__init__()
        self.server_id = "jf1"
        self.server_name = "Jelly"
        self.server_version = "12.0.0"
        self.connect_status = True
        self.uploads = []
        movie_native = {"Id": "m1"}
        self.movie = MediaServerItem(
            item_id="m1",
            item_type="movie",
            title="Heat",
            year=1995,
            provider_ids={"tmdb": "949"},
            library_key="jf1:lib1",
            library_name="Movies",
            paths=["/movies/Heat (1995)/Heat.mkv"],
            native=movie_native,
            client=self,
        )

    def get_server_info(self):
        return MediaServerInfo(self.server_id, self.server_name, self.server_version)

    def get_libraries(self):
        return [MediaServerLibrary(key="lib1", title="Movies", type="movie")]

    def get_library_items(self, library_key, item_types=None):
        return [self.movie] if library_key == "lib1" else []

    def get_collections(self, library_key=None):
        return []

    def get_collection_items(self, collection):
        return []

    def get_seasons(self, show):
        return []

    def get_library_seasons(self, library_key):
        return []

    def find_by_field(self, field, value, library_key, include_collections=True):
        return []

    def find_by_provider_ids(self, provider_ids, media_type, library_keys=None, title=None, year=None):
        if provider_ids.get("tmdb") == "949":
            return [self.movie]
        return []

    def find_by_title(self, title, media_type=None, library_keys=None):
        return [self.movie] if title == "Heat" else []

    def search(self, query, media_types=None, limit=30):
        return [self.movie] if query.lower() in "heat" else []

    def upload_image(self, item, kind, filepath):
        if kind == IMAGE_KIND_SQUAREART:
            return False
        self.uploads.append((item.item_id, kind, filepath))
        return True

    def image_url(self, item, max_width=None):
        return item.thumb_path


J_MOVIES = {"J": [{"key": "lib1", "title": "Movies", "enabled": True}]}
P_MOVIES = {"P": [{"key": "fake_key_Movies", "title": "Movies", "enabled": True}]}


def _patch_jellyfin(monkeypatch):
    import util.media_server.jellyfin as jf_mod

    monkeypatch.setattr(jf_mod, "JellyfinClient", _FakeJellyfinClient)


def test_get_instances_includes_jellyfin_with_type(test_db):
    test_db.add(Setting(key="plex_instances", value=json.dumps([
        {"name": "P", "url": "http://p", "api_key": "t"},
        {"name": "J", "url": "http://j", "api_key": "k", "type": "jellyfin"},
    ])))
    test_db.commit()

    service = AssetUploadService(test_db)
    instances = service._get_plex_instances()
    assert [(i["name"], i["type"]) for i in instances] == [("P", "plex"), ("J", "jellyfin")]


def test_connect_routes_jellyfin_instances(test_db, monkeypatch):
    _patch_jellyfin(monkeypatch)
    service = AssetUploadService(test_db)
    client = service._connect_media_server_client(
        {"name": "J", "url": "http://j", "api_key": "k", "type": "jellyfin"}
    )
    assert client is not None and client.server_type == "jellyfin"


def test_build_index_over_jellyfin_instance(test_db, monkeypatch):
    _patch_jellyfin(monkeypatch)
    service = AssetUploadService(test_db)
    index, totals = service._build_plex_index(
        [{"name": "J", "url": "http://j", "api_key": "k", "type": "jellyfin"}],
        J_MOVIES,
    )
    assert [m.item_id for m in index["movies"]["heat"]] == ["m1"]
    assert [m.item_id for m in index["movies"]["id:tmdb:949"]] == ["m1"]
    assert totals == [
        {"instance": "J", "library": "Movies", "section_type": "movie", "items": 1, "collections": 0, "no_ids": 0}
    ]


def test_a_full_run_keeps_the_client_its_index_read_each_server_with(test_db, monkeypatch):
    import services.asset_upload as upload_module

    _patch_jellyfin(monkeypatch)
    instance = {"name": "J", "url": "http://j", "api_key": "k", "type": "jellyfin"}
    service = AssetUploadService(test_db)
    index, _ = service._build_plex_index([instance], J_MOVIES)
    monkeypatch.setattr(upload_module, "create_media_server_client", lambda inst: pytest.fail("the server was connected to again"))
    assert service._run_client(instance) is index["movies"]["heat"][0].client


def test_the_overlay_engine_lists_through_the_runs_own_clients(test_db, monkeypatch):
    """The badge pass asked each server for everything a second time through clients of its own."""
    import services.asset_upload as upload_module
    from services.overlays.config import save_config

    save_config(test_db, {"enabled": True, "types": {"rating": {"enabled": True}}})
    service = AssetUploadService(test_db)
    read_by_index = object()
    service._run_clients = {"J": read_by_index}
    made = []
    monkeypatch.setattr(upload_module, "create_media_server_client", lambda inst: made.append(inst["name"]) or object())
    engine = service.overlays
    assert engine._client_factory({"name": "J"}) is read_by_index and made == []
    other = engine._client_factory({"name": "Loft"})  # a server the index did not read: one client for the job
    assert engine._client_factory({"name": "Loft"}) is other and made == ["Loft"]


def test_a_server_the_engine_could_not_reach_is_asked_again(test_db, monkeypatch):
    import services.asset_upload as upload_module

    service = AssetUploadService(test_db)
    answers = [None, "client"]
    monkeypatch.setattr(upload_module, "create_media_server_client", lambda inst: answers.pop(0))
    assert service._run_client({"name": "J"}) is None
    assert service._run_client({"name": "J"}) == "client"


def test_build_index_warns_about_a_library_whose_items_carry_no_ids(test_db, monkeypatch):
    """A legacy-agent library arrives with no provider ids at all; say so once per library,
    because every downstream stage quietly degrades to title-only matching for it."""
    import services.asset_upload as pu

    _patch_jellyfin(monkeypatch)
    captured = []
    monkeypatch.setattr(pu, "log_warning", lambda tag, msg, **kw: captured.append(msg))
    service = AssetUploadService(test_db)
    client = service._connect_media_server_client({"name": "J", "url": "http://j", "api_key": "k", "type": "jellyfin"})
    client.movie.provider_ids = {}
    monkeypatch.setattr(service, "_connect_media_server_client", lambda instance, **_kw: client)

    _, totals = service._build_plex_index([{"name": "J", "url": "http://j", "api_key": "k", "type": "jellyfin"}], J_MOVIES)

    assert totals[0]["no_ids"] == 1
    header = next(i for i, m in enumerate(captured) if "J / Movies: 1 of 1 movies carry no TMDB/TVDB/IMDb id" in m)
    assert captured[header + 1] == "    Heat (1995)"


def test_idless_warning_caps_named_items_and_sends_the_rest_to_debug(monkeypatch):
    import services.asset_upload as pu
    from util.media_server.types import IDLESS_DETAIL_LIMIT

    warned, debugged = [], []
    monkeypatch.setattr(pu, "log_warning", lambda tag, msg, **kw: warned.append(msg))
    monkeypatch.setattr(pu, "log_debug", lambda tag, msg, **kw: debugged.append(msg))
    items = [
        MediaServerItem(item_id=str(n), item_type="movie", title=f"Film {n}", year=2000, guid=f"local://{n}")
        for n in range(IDLESS_DETAIL_LIMIT + 2)
    ]

    AssetUploadService._warn_idless_library("Plex", "Movies", "movie", 2460, items)

    assert warned[0].startswith("Plex / Movies: 17 of 2,460 movies carry no TMDB/TVDB/IMDb id")
    assert warned[1] == "    Film 0 (2000) — not matched in Plex (local://0)"
    assert len(warned) == 1 + IDLESS_DETAIL_LIMIT + 1
    assert warned[-1] == "    ... and 2 more (enable debug logging for the full list)"
    assert debugged == [
        "    Film 15 (2000) — not matched in Plex (local://15)",
        "    Film 16 (2000) — not matched in Plex (local://16)",
    ]


def test_targeted_index_over_jellyfin_instance(test_db, monkeypatch):
    _patch_jellyfin(monkeypatch)
    service = AssetUploadService(test_db)
    index, totals = service._build_plex_index_targeted(
        [{"name": "J", "url": "http://j", "api_key": "k", "type": "jellyfin"}],
        J_MOVIES,
        tmdb_id=949,
        title="Heat",
        year=1995,
        media_type="movie",
    )
    assert [m.item_id for m in index["movies"]["id:tmdb:949"]] == ["m1"]
    assert totals[0]["instance"] == "J"


def test_squareart_capability_gating(test_db):
    service = AssetUploadService(test_db)
    jf = _FakeJellyfinClient("http://j", "k")
    item = jf.movie
    assert service._item_supports_image_kind(item, IMAGE_KIND_POSTER) is True
    assert service._item_supports_image_kind(item, IMAGE_KIND_SQUAREART) is False

    class _PlexLike(_FakeJellyfinClient):
        capabilities = frozenset({CAP_SQUAREART})

    plex_like = _PlexLike("http://p", "t")
    plex_item = MediaServerItem(item_id="x", item_type="movie", title="X", client=plex_like)
    assert service._item_supports_image_kind(plex_item, IMAGE_KIND_SQUAREART) is True


class _FakeJellyfinWithCollections(_FakeJellyfinClient):
    def __init__(self, url, api_key, logger=None, app_version=""):
        super().__init__(url, api_key, logger=logger, app_version=app_version)
        self.boxset = MediaServerItem(
            item_id="box1",
            item_type="collection",
            title="Fast Saga",
            added_at="2026-08-01T00:00:00",
            client=self,
        )

    def get_collections(self, library_key=None):
        return [self.boxset]

    def get_collection_items(self, collection):
        return [self.movie] if collection.item_id == "box1" else []

    def find_by_field(self, field, value, library_key, include_collections=True):
        if field == "label" and value == "HasBorder":
            return [self.movie]
        return []


def _patch_jellyfin_with_collections(monkeypatch):
    import util.media_server.jellyfin as jf_mod

    monkeypatch.setattr(jf_mod, "JellyfinClient", _FakeJellyfinWithCollections)


def test_renamer_collections_from_jellyfin(test_db, monkeypatch):
    _patch_jellyfin_with_collections(monkeypatch)
    from services.asset_renamer import AssetRenamerService

    service = AssetRenamerService(test_db)
    media_dict = {"movies": [], "shows": [], "collections": []}
    service._fetch_media_server_collections(
        {"name": "J", "url": "http://j", "api_key": "k", "type": "jellyfin"},
        media_dict,
    )
    assert len(media_dict["collections"]) == 1
    entry = media_dict["collections"][0]
    assert entry["title"] == "Fast Saga"
    assert entry["instance"] == "J"  # box sets are server-global, no library suffix
    assert entry["library_type"] == "movie"
    assert entry["added"] == "2026-08-01T00:00:00"


def test_a_collection_carries_its_servers_own_name_language_and_tmdb_id(test_db, monkeypatch):
    class German(_FakeJellyfinWithCollections):
        def __init__(self, url, api_key, logger=None, app_version=""):
            super().__init__(url, api_key, logger=logger, app_version=app_version)
            self.boxset.title = "Fünf Freunde Filmreihe"
            self.boxset.library_key = "jf1:lib1"
            self.boxset.provider_ids = {"tmdb": "181283"}

        def get_libraries(self):
            return [MediaServerLibrary(key="lib1", title="Filme", type="movie", language="de")]

    import util.media_server.jellyfin as jf_mod

    monkeypatch.setattr(jf_mod, "JellyfinClient", German)
    from services.asset_renamer import AssetRenamerService

    media_dict = {"movies": [], "shows": [], "collections": []}
    AssetRenamerService(test_db)._fetch_media_server_collections({"name": "J", "url": "http://j", "api_key": "k", "type": "jellyfin"}, media_dict)

    entry = media_dict["collections"][0]
    assert (entry["title"], entry["folder"]) == ("Funf Freunde Filmreihe", "Funf Freunde Filmreihe")  # kept in ASCII, as before
    assert (entry["server_title"], entry["language"], entry["tmdb_id_ref"]) == ("Fünf Freunde Filmreihe", "de", 181283)


def test_a_collection_its_server_names_no_tmdb_id_of_carries_none(test_db, monkeypatch):
    _patch_jellyfin_with_collections(monkeypatch)
    from services.asset_renamer import AssetRenamerService

    media_dict = {"movies": [], "shows": [], "collections": []}
    AssetRenamerService(test_db)._fetch_media_server_collections({"name": "J", "url": "http://j", "api_key": "k", "type": "jellyfin"}, media_dict)

    entry = media_dict["collections"][0]
    assert "tmdb_id_ref" not in entry and (entry["server_title"], entry["language"]) == ("Fast Saga", "")


def test_renamer_collections_jellyfin_skipped_when_no_libraries_selected(test_db, monkeypatch):
    _patch_jellyfin_with_collections(monkeypatch)
    from services.asset_renamer import AssetRenamerService

    service = AssetRenamerService(test_db)
    media_dict = {"movies": [], "shows": [], "collections": []}
    service._fetch_media_server_collections(
        {"name": "J", "url": "http://j", "api_key": "k", "type": "jellyfin"},
        media_dict,
        selected_libraries=["OtherPlex:1"],
    )
    assert media_dict["collections"] == []


def test_border_rules_query_jellyfin_instance(test_db, monkeypatch):
    _patch_jellyfin_with_collections(monkeypatch)
    from services.plex_border_rules import PlexBorderRule, _query_plex_matches

    test_db.add(Setting(key="plex_instances", value=json.dumps([
        {"name": "J", "url": "http://j", "api_key": "k", "type": "jellyfin"},
    ])))
    test_db.add(Setting(key="border_replacer_rule_libraries", value=json.dumps(["J:lib1"])))
    test_db.commit()

    label_rule = PlexBorderRule(
        name="tagged", match="label", value="HasBorder", mode="include", colors=["#fff"], style_opts={}
    )
    collection_rule = PlexBorderRule(
        name="saga", match="collection", value="Fast Saga", mode="include", colors=["#000"], style_opts={}
    )
    scanned, had_errors = _query_plex_matches(test_db, [label_rule, collection_rule])
    assert scanned == 1 and had_errors is False
    assert "tmdb:949" in label_rule.match_keys  # tag query found the movie
    assert "tmdb:949" in collection_rule.match_keys  # box-set membership found it too


def test_jellyfin_collections_indexed_once_across_libraries(test_db, monkeypatch):
    """Server-global box sets must not be re-indexed (and re-counted) per library."""

    class _TwoLibraryJellyfin(_FakeJellyfinWithCollections):
        def __init__(self, url, api_key, logger=None, app_version=""):
            super().__init__(url, api_key, logger=logger, app_version=app_version)
            self.collection_queries = 0

        def get_libraries(self):
            return [
                MediaServerLibrary(key="lib1", title="Movies", type="movie"),
                MediaServerLibrary(key="lib2", title="TV Shows", type="show"),
            ]

        def get_collections(self, library_key=None):
            self.collection_queries += 1
            return [self.boxset]

    import util.media_server.jellyfin as jf_mod
    monkeypatch.setattr(jf_mod, "JellyfinClient", _TwoLibraryJellyfin)

    service = AssetUploadService(test_db)
    index, totals = service._build_plex_index(
        [{"name": "J", "url": "http://j", "api_key": "k", "type": "jellyfin"}],
        {"J": [{"key": "lib1", "title": "Movies", "enabled": True}, {"key": "lib2", "title": "TV Shows", "enabled": True}]},
    )
    assert sum(t["collections"] for t in totals) == 1
    assert len(index["collections"]["fastsaga"]) == 1


def test_client_upload_dispatch_and_squareart_refusal(test_db):
    service = AssetUploadService(test_db)
    jf = _FakeJellyfinClient("http://j", "k")
    item = jf.movie
    service._client_upload(item, IMAGE_KIND_POSTER, "/tmp/p.jpg")
    assert jf.uploads == [("m1", IMAGE_KIND_POSTER, "/tmp/p.jpg")]

    try:
        service._client_upload(item, IMAGE_KIND_SQUAREART, "/tmp/s.jpg")
        raised = False
    except RuntimeError:
        raised = True
    assert raised


def test_record_server_identity_two_connects_one_session(test_db):
    """Two instance connects in one run must not stage duplicate settings rows.
    The prod session runs autoflush=False, so the second get_setting missed the
    first pending insert, staged a duplicate key, and the IntegrityError then
    detonated inside the NEXT job-status commit (zombie running job row)."""
    import json
    from models.setting import get_setting

    service = AssetUploadService(test_db)

    plex_like = _FakeJellyfinClient("http://p", "t")
    plex_like.server_id = "plexsrv"
    plex_like.server_type = "plex"
    plex_like.instance_name = "dev-plex"
    jf = _FakeJellyfinClient("http://j", "k")
    jf.instance_name = "dev-jelly"

    service._record_server_identity(plex_like)
    service._record_server_identity(jf)

    stored = json.loads(get_setting(test_db, "media_server_id_map").value)
    assert stored == {
        "plexsrv": {"name": "dev-plex", "type": "plex", "libraries": {"lib1": "Movies"}},
        "jf1": {"name": "dev-jelly", "type": "jellyfin", "libraries": {"lib1": "Movies"}},
    }
    # The session must remain usable for the job-status write that follows
    test_db.commit()


class _FakeEmptyJellyfinClient(_FakeJellyfinClient):
    """A Jellyfin server that has not scanned the item in yet."""

    def find_by_provider_ids(self, provider_ids, media_type, library_keys=None, title=None, year=None):
        return []

    def find_by_title(self, title, media_type=None, library_keys=None):
        return []


_BOTH_SERVERS = [
    {"name": "P", "url": "http://p", "api_key": "t", "type": "plex"},
    {"name": "J", "url": "http://j", "api_key": "k", "type": "jellyfin"},
]


def _plex_that_stalls(monkeypatch, silent_asks):
    """A Plex that connects but times out listing its libraries for the first `silent_asks`
    asks, then lists Heat. Returns the list of asks made, and a clock the test can move."""
    import plexapi.server as plexapi_server
    import requests
    import services.asset_upload as pu
    from asset_upload_fakes import _FakePlexSection, _SimplePlex

    asks = []
    section = _FakePlexSection(section_type="movie", title="Movies", guid_results=[_SimplePlex("movie", "Heat", key="7")])

    class _Library:
        def sections(self):
            asks.append(1)
            if len(asks) <= silent_asks:
                raise requests.exceptions.ReadTimeout("Read timed out. (read timeout=30)")
            return [section]

    class _Server:
        library = _Library()

    clock = [1000.0]
    monkeypatch.setattr(plexapi_server, "PlexServer", lambda url, token: _Server())
    monkeypatch.setattr(pu.time, "monotonic", lambda: clock[0])
    return asks, clock


def test_a_webhook_search_goes_on_without_a_server_that_does_not_answer(test_db, monkeypatch):
    """Plex connects but times out listing its libraries: Jellyfin is still searched and indexed,
    and Plex is named as a server the job waits for instead of failing the search."""
    import services.asset_upload as pu

    _patch_jellyfin(monkeypatch)
    asks, _clock = _plex_that_stalls(monkeypatch, silent_asks=99)
    errors = []
    monkeypatch.setattr(pu, "log_error", lambda tag, msg, **kw: errors.append(msg))
    service = AssetUploadService(test_db)

    index, totals = service._build_plex_index_targeted(
        _BOTH_SERVERS, {**P_MOVIES, **J_MOVIES}, tmdb_id=949, title="Heat", year=1995, media_type="movie"
    )

    assert [t["instance"] for t in totals] == ["J"]
    assert [m.item_id for m in index["movies"]["id:tmdb:949"]] == ["m1"]
    assert service.webhook_pending_servers() == service.unanswered_servers() == ["Plex 'P'"]
    assert service.webhook_pending_instances() == ["P"]
    assert len(asks) == 1
    assert len(errors) == 1 and errors[0].startswith("Plex 'P' did not answer when asked for its libraries")


def test_a_silent_server_is_asked_again_only_after_the_wait_and_three_times_at_most(test_db, monkeypatch):
    """A webhook job searches every few seconds. A server that does not answer is left alone
    until the wait has passed, and after the third ask the job stops waiting for it."""
    import services.asset_upload as pu

    _patch_jellyfin(monkeypatch)
    asks, clock = _plex_that_stalls(monkeypatch, silent_asks=99)
    errors = []
    monkeypatch.setattr(pu, "log_error", lambda tag, msg, **kw: errors.append(msg))
    service = AssetUploadService(test_db)

    def search():
        service._build_plex_index_targeted(
            _BOTH_SERVERS, {**P_MOVIES, **J_MOVIES}, tmdb_id=949, title="Heat", year=1995, media_type="movie"
        )

    search()
    clock[0] += 5
    search()
    assert len(asks) == 1  # too soon: not asked again
    assert service.webhook_pending_servers() == ["Plex 'P'"]

    clock[0] += AssetUploadService.SERVER_ASK_WAIT_SECONDS
    search()
    assert len(asks) == 2 and service.webhook_pending_servers() == ["Plex 'P'"]

    clock[0] += AssetUploadService.SERVER_ASK_WAIT_SECONDS
    search()
    assert len(asks) == 3
    assert service.webhook_pending_servers() == []  # asked three times: the job stops waiting
    assert service.unanswered_servers() == ["Plex 'P'"]  # and still names it

    clock[0] += 10 * AssetUploadService.SERVER_ASK_WAIT_SECONDS
    search()
    _, full_totals = service._build_plex_index(_BOTH_SERVERS, {**P_MOVIES, **J_MOVIES})  # the job's last-resort full index
    assert len(asks) == 3
    assert [t["instance"] for t in full_totals] == ["J"] and service.unanswered_servers() == ["Plex 'P'"]
    assert len(errors) == 1  # said once, not on every search


def test_a_server_that_answers_on_a_later_ask_is_searched_then(test_db, monkeypatch):
    _patch_jellyfin(monkeypatch)
    asks, clock = _plex_that_stalls(monkeypatch, silent_asks=1)
    service = AssetUploadService(test_db)
    selected = {**P_MOVIES, **J_MOVIES}

    service._build_plex_index_targeted(_BOTH_SERVERS, selected, tmdb_id=949, title="Heat", year=1995, media_type="movie")
    assert service.webhook_pending_servers() == ["Plex 'P'"]

    clock[0] += AssetUploadService.SERVER_ASK_WAIT_SECONDS
    _, totals = service._build_plex_index_targeted(
        [_BOTH_SERVERS[0]], selected, tmdb_id=949, title="Heat", year=1995, media_type="movie"
    )

    assert [t["instance"] for t in totals] == ["P"]
    assert service.webhook_pending_servers() == service.unanswered_servers() == []


def test_a_full_run_asks_a_silent_server_again_before_going_on_without_it(test_db, monkeypatch):
    import services.asset_upload as pu

    _patch_jellyfin(monkeypatch)
    asks, _clock = _plex_that_stalls(monkeypatch, silent_asks=99)
    waits, warnings, errors = [], [], []
    monkeypatch.setattr(pu.time, "sleep", lambda seconds: waits.append(seconds))
    monkeypatch.setattr(pu, "log_warning", lambda tag, msg, **kw: warnings.append(msg))
    monkeypatch.setattr(pu, "log_error", lambda tag, msg, **kw: errors.append(msg))
    service = AssetUploadService(test_db)

    _, totals = service._build_plex_index(_BOTH_SERVERS, {**P_MOVIES, **J_MOVIES})

    assert [t["instance"] for t in totals] == ["J"]
    assert len(asks) == 3 and waits == [30, 30]
    assert [w for w in warnings if "Asking again in 30s" in w][0].endswith("(attempt 1 of 3)")
    assert len(errors) == 1 and errors[0].endswith("Skipped for this run after 3 attempts")
    assert service.unanswered_servers() == ["Plex 'P'"]


def test_a_full_run_indexes_a_server_that_answers_on_the_second_ask(test_db, monkeypatch):
    import services.asset_upload as pu

    _patch_jellyfin(monkeypatch)
    asks, _clock = _plex_that_stalls(monkeypatch, silent_asks=1)
    monkeypatch.setattr(pu.time, "sleep", lambda seconds: None)
    service = AssetUploadService(test_db)

    _, totals = service._build_plex_index(_BOTH_SERVERS, {**P_MOVIES, **J_MOVIES})

    assert sorted(t["instance"] for t in totals) == ["J", "P"]
    assert len(asks) == 2
    assert service.unanswered_servers() == []


class _FakeSilentJellyfinClient(_FakeJellyfinClient):
    """A Jellyfin that connects but gives no answer to the library list request."""

    def require_libraries(self):
        raise ConnectionError("no answer to the library list request")


def test_a_jellyfin_that_does_not_list_its_libraries_is_waited_for_like_plex(test_db, monkeypatch):
    import plexapi.server as plexapi_server
    import services.asset_upload as pu
    import util.media_server.jellyfin as jf_mod
    from asset_upload_fakes import _FakePlexSection, _FakePlexServerForTargeted, _SimplePlex

    section = _FakePlexSection(section_type="movie", title="Movies", guid_results=[_SimplePlex("movie", "Heat", key="7")])
    monkeypatch.setattr(plexapi_server, "PlexServer", lambda url, token: _FakePlexServerForTargeted([section]))
    monkeypatch.setattr(jf_mod, "JellyfinClient", _FakeSilentJellyfinClient)
    errors = []
    monkeypatch.setattr(pu, "log_error", lambda tag, msg, **kw: errors.append(msg))
    service = AssetUploadService(test_db)

    _, totals = service._build_plex_index_targeted(
        _BOTH_SERVERS, {**P_MOVIES, **J_MOVIES}, tmdb_id=949, title="Heat", year=1995, media_type="movie"
    )

    assert [t["instance"] for t in totals] == ["P"]
    assert service.webhook_pending_servers() == service.unanswered_servers() == ["Jellyfin 'J'"]
    assert errors == ["Jellyfin 'J' did not answer when asked for its libraries: no answer to the library list request"]


def test_index_skips_a_server_with_no_library_selected(test_db, monkeypatch):
    _patch_jellyfin(monkeypatch)
    service = AssetUploadService(test_db)
    connected = []
    connect = service._connect_media_server_client
    monkeypatch.setattr(service, "_connect_media_server_client", lambda instance, **kw: connected.append(instance["name"]) or connect(instance, **kw))
    instances = [{"name": "J", "url": "http://j", "api_key": "k", "type": "jellyfin"}]

    assert service._build_plex_index(instances, {})[1] == []
    assert service._build_plex_index_targeted(instances, {}, tmdb_id=949, title="Heat", year=1995, media_type="movie") == ({}, [])
    assert connected == []
    assert service._build_plex_index(instances, J_MOVIES)[1] and connected == ["J"]


def test_targeted_index_reports_scoped_server_without_the_item(test_db, monkeypatch):
    """Plex has the new movie, Jellyfin has not scanned it yet: the index carries Plex and
    names Jellyfin as pending so the webhook keeps retrying instead of stopping at Plex."""
    import plexapi.server as plexapi_server
    import util.media_server.jellyfin as jf_mod
    from asset_upload_fakes import _FakePlexSection, _FakePlexServerForTargeted, _SimplePlex

    section = _FakePlexSection(
        section_type="movie", title="Movies", guid_results=[_SimplePlex("movie", "Heat", key="7")]
    )
    monkeypatch.setattr(plexapi_server, "PlexServer", lambda url, token: _FakePlexServerForTargeted([section]))
    monkeypatch.setattr(jf_mod, "JellyfinClient", _FakeEmptyJellyfinClient)
    service = AssetUploadService(test_db)
    instances = [
        {"name": "P", "url": "http://p", "api_key": "t", "type": "plex"},
        {"name": "J", "url": "http://j", "api_key": "k", "type": "jellyfin"},
    ]
    selected = {
        "P": [{"key": "fake_key_Movies", "title": "Movies", "enabled": True}],
        "J": [{"key": "lib1", "title": "Movies", "enabled": True}],
    }

    index, totals = service._build_plex_index_targeted(
        instances, selected, tmdb_id=949, title="Heat", year=1995, media_type="movie"
    )

    assert index["movies"]
    assert [t["instance"] for t in totals] == ["P"]
    assert service.webhook_pending_servers() == ["Jellyfin 'J' / Movies"]

    # A server the Arr-instance map left out of the scope is not expected to hold the item
    index, _ = service._build_plex_index_targeted(
        instances, {"P": selected["P"]}, tmdb_id=949, title="Heat", year=1995, media_type="movie"
    )
    assert index["movies"]
    assert service.webhook_pending_servers() == []


def _targeted_movie_index(service, instances, selected):
    return service._build_plex_index_targeted(
        instances, selected, tmdb_id=949, title="Heat", year=1995, media_type="movie"
    )


def _jellyfin_with_other_items(monkeypatch, *others):
    """Plex has Heat (1995). Jellyfin has not scanned it in and answers a search for that name with other items."""
    import plexapi.server as plexapi_server
    import util.media_server.jellyfin as jf_mod
    from asset_upload_fakes import _FakePlexSection, _FakePlexServerForTargeted, _SimplePlex

    class _Jellyfin(_FakeEmptyJellyfinClient):
        def find_by_title(self, title, media_type=None, library_keys=None):
            return [
                MediaServerItem(item_id=f"m{number}", item_type="movie", library_key="jf1:lib1", library_name="Movies", client=self, **other)
                for number, other in enumerate(others, start=2)
            ]

    section = _FakePlexSection(section_type="movie", title="Movies", guid_results=[_SimplePlex("movie", "Heat", key="7")])
    monkeypatch.setattr(plexapi_server, "PlexServer", lambda url, token: _FakePlexServerForTargeted([section]))
    monkeypatch.setattr(jf_mod, "JellyfinClient", _Jellyfin)


@pytest.mark.parametrize("other, named", [
    pytest.param({"title": "Heat 2", "year": 2027, "provider_ids": {"tmdb": "1100", "imdb": "tt9"}}, "Heat 2 (2027)", id="a sequel"),
    pytest.param({"title": "Heat", "year": 1972, "provider_ids": {"tmdb": "1100"}}, "Heat (1972)", id="a remake"),
    pytest.param({"title": "Heat", "year": None, "provider_ids": {"tmdb": "1100"}}, "Heat", id="no year"),
    pytest.param({"title": "Heat Wave", "year": 1995, "provider_ids": {"tmdb": "1100"}}, "Heat Wave (1995)", id="a like name of the wanted year"),
])
def test_another_title_under_the_same_name_is_not_the_one_a_webhook_asks_for(test_db, monkeypatch, other, named):
    """Jellyfin answers the name search with an item whose own ids say it is another title, and that is
    not the wanted year's item under the wanted name or in the wanted folder. Jellyfin is still a server
    the job waits for, and the log names what was left out."""
    import services.asset_upload as pu

    _jellyfin_with_other_items(monkeypatch, {"paths": ["/movies/Another Heat/Heat.mkv"], **other})
    said = []
    monkeypatch.setattr(pu, "log_debug", lambda tag, msg, **kw: said.append(msg))
    service = AssetUploadService(test_db)

    index, totals = _targeted_movie_index(service, _BOTH_SERVERS, {**P_MOVIES, **J_MOVIES})

    assert [t["instance"] for t in totals] == ["P"]
    assert {item.title for items in index["movies"].values() for item in items} == {"Heat"}
    assert service.webhook_pending_servers() == ["Jellyfin 'J' / Movies"]
    assert [msg.rsplit(" in ", 1)[0] for msg in said if msg.startswith("Targeted search: J")] == [
        f"Targeted search: J / Movies: no match by id; {named} left out, another title by its ids"
    ]


@pytest.mark.parametrize("other", [
    pytest.param({"title": "Heat", "year": 1996}, id="another year, no ids"),
    pytest.param({"title": "Heat", "year": 1996, "provider_ids": {"imdb": "tt9"}}, id="another year, an id the webhook did not bring"),
    pytest.param({"title": "Heat", "year": 1995, "provider_ids": {"tmdb": "1100"}, "paths": ["/movies/Elsewhere/Heat.mkv"]},
                 id="other ids, the wanted year and name"),
    pytest.param({"title": "Hitze", "original_title": "Heat", "year": 1995, "provider_ids": {"tmdb": "1100"}, "paths": ["/movies/Elsewhere/Heat.mkv"]},
                 id="other ids, the wanted year and original name"),
    pytest.param({"title": "Hitze", "year": 1995, "provider_ids": {"tmdb": "1100"}}, id="other ids, the wanted year and folder"),
])
def test_a_name_match_that_nothing_says_is_another_title_still_counts(test_db, monkeypatch, other):
    """Still taken: an item with no id to compare, and one with other ids that is of the wanted year
    under the wanted name or in the wanted folder (a full run sends that one its poster too)."""
    _jellyfin_with_other_items(monkeypatch, {"paths": ["/movies/Heat (1995)/Heat.mkv"], **other})
    service = AssetUploadService(test_db)

    _, totals = _targeted_movie_index(service, _BOTH_SERVERS, {**P_MOVIES, **J_MOVIES})

    assert [t["instance"] for t in totals] == ["P", "J"]
    assert service.webhook_pending_servers() == []


@pytest.mark.parametrize("other, waited_for", [
    pytest.param({"title": "Heat 2", "year": 2027, "provider_ids": {"tmdb": "1100"}, "paths": ["/movies/Heat 2 (2027)/Heat 2.mkv"]},
                 ["Jellyfin 'J' / Movies"], id="another name"),
    pytest.param({"title": "Heat", "year": 2027, "provider_ids": {"tmdb": "1100"}, "paths": ["/movies/Elsewhere/Heat.mkv"]},
                 [], id="the same name"),
])
def test_a_webhook_with_no_year_goes_by_the_name_alone(test_db, monkeypatch, other, waited_for):
    """No year to compare: an item with other ids counts only under the wanted name."""
    _jellyfin_with_other_items(monkeypatch, other)
    service = AssetUploadService(test_db)

    service._build_plex_index_targeted(_BOTH_SERVERS, {**P_MOVIES, **J_MOVIES}, tmdb_id=949, title="Heat", year=None, media_type="movie")

    assert service.webhook_pending_servers() == waited_for


@pytest.mark.parametrize("folder, another", [("/tv/Heat (1995)", False), ("/tv/Hitze (1995)", True)])
def test_a_show_is_tied_to_the_wanted_name_by_its_own_folder(test_db, folder, another):
    """A show's path is its folder, a movie's is a file in it: each is read its own way."""
    show = MediaServerItem(item_id="s1", item_type="show", title="Hitze", year=1995, provider_ids={"tvdb": "7"}, paths=[folder])

    assert AssetUploadService(test_db)._is_another_title(show, {"tvdb": "9"}, "Heat", 1995) is another


def test_an_item_of_the_wanted_year_is_taken_over_the_others_of_its_name(test_db, monkeypatch):
    """The name search answers with the wanted year's item and a later one: the wanted year's alone is taken."""
    _jellyfin_with_other_items(
        monkeypatch,
        {"title": "Heat", "year": 2027, "paths": ["/movies/Heat (2027)/Heat.mkv"]},
        {"title": "Heat", "year": 1995, "paths": ["/movies/Heat (1995)/Heat.mkv"]},
    )
    service = AssetUploadService(test_db)

    index, totals = _targeted_movie_index(service, _BOTH_SERVERS, {**P_MOVIES, **J_MOVIES})

    assert [t["instance"] for t in totals] == ["P", "J"]
    assert {item.year for items in index["movies"].values() for item in items if item.client.server_type == "jellyfin"} == {1995}


@pytest.mark.parametrize("wanted, item_ids, another", [
    ({"tmdb": "949", "imdb": "tt1"}, {"tmdb": "1100", "imdb": "tt9"}, True),
    ({"tmdb": "949"}, {"tmdb": "1100", "tvdb": "5"}, True),
    ({"tmdb": "949", "imdb": "tt1"}, {"tmdb": "1100", "imdb": "TT1 "}, False),  # one id agrees
    ({"tmdb": "949"}, {"imdb": "tt9"}, False),  # nothing to compare
    ({"tmdb": "949"}, {}, False),
    ({}, {"tmdb": "1100"}, False),
    ({"tmdb": "", "imdb": "tt1"}, {"tmdb": "1100"}, False),  # an id the webhook left empty is not compared
])
def test_ids_say_another_title_only_when_none_of_the_shared_ones_agree(wanted, item_ids, another):
    from util.media_server.types import provider_ids_conflict

    assert provider_ids_conflict(wanted, item_ids) is another


def test_targeted_index_waits_for_jellyfin_to_rescan_an_upgraded_movie_file(test_db, monkeypatch):
    """Radarr renamed the file on upgrade. Jellyfin still lists the movie under the old file
    and will replace that item on rescan, so it counts as not scanned yet. Plex keeps its item
    across an upgrade, so its match stands whatever the file is called."""
    import plexapi.server as plexapi_server
    from asset_upload_fakes import _FakePlexSection, _FakePlexServerForTargeted, _SimplePlex

    section = _FakePlexSection(
        section_type="movie", title="Movies", guid_results=[_SimplePlex("movie", "Heat", key="7")]
    )
    monkeypatch.setattr(plexapi_server, "PlexServer", lambda url, token: _FakePlexServerForTargeted([section]))
    _patch_jellyfin(monkeypatch)
    service = AssetUploadService(test_db)
    instances = [
        {"name": "P", "url": "http://p", "api_key": "t", "type": "plex"},
        {"name": "J", "url": "http://j", "api_key": "k", "type": "jellyfin"},
    ]
    selected = {
        "P": [{"key": "fake_key_Movies", "title": "Movies", "enabled": True}],
        "J": [{"key": "lib1", "title": "Movies", "enabled": True}],
    }

    service.set_expected_movie_file("/data/movies/Heat (1995)/Heat (1995) Bluray-1080p.mkv")
    index, totals = _targeted_movie_index(service, instances, selected)
    assert index["movies"]
    assert [t["instance"] for t in totals] == ["P"]
    assert service.webhook_pending_servers() == ["Jellyfin 'J' / Movies"]

    # Same file name after the upgrade, or the rescan done: the Jellyfin item is the real one
    service.set_expected_movie_file("C:\\Movies\\Heat (1995)\\HEAT.mkv")
    _, totals = _targeted_movie_index(service, instances, selected)
    assert [t["instance"] for t in totals] == ["P", "J"]
    assert service.webhook_pending_servers() == []


def _loading_plex_movie(key: str):
    from xml.etree.ElementTree import Element
    from asset_upload_fakes import _SimplePlex

    movie = _SimplePlex("movie", "Heat", key=key)
    movie._data = Element("Video", type="movie")  # the row carries no updatedAt until Plex has loaded the details
    return movie


def test_targeted_index_leaves_an_item_plex_is_still_loading_alone(test_db, monkeypatch):
    """Fetching or changing a new Plex item before its details are loaded damages them, so it is
    no target yet and its server counts as pending."""
    import plexapi.server as plexapi_server
    from asset_upload_fakes import _FakePlexSection, _FakePlexServerForTargeted

    movie = _loading_plex_movie("7")
    section = _FakePlexSection(section_type="movie", title="Movies", guid_results=[movie])
    monkeypatch.setattr(plexapi_server, "PlexServer", lambda url, token: _FakePlexServerForTargeted([section]))
    service = AssetUploadService(test_db)
    instances = [{"name": "P", "url": "http://p", "api_key": "t", "type": "plex"}]

    assert _targeted_movie_index(service, instances, P_MOVIES) == ({}, [])
    assert service.webhook_pending_servers() == service.webhook_loading_servers() == ["Plex 'P' / Movies"]
    assert service.webhook_pending_instances() == ["P"]

    movie._data.set("updatedAt", "1794461217")
    index, totals = _targeted_movie_index(service, instances, P_MOVIES)
    assert index["movies"] and [t["instance"] for t in totals] == ["P"]
    assert service.webhook_pending_servers() == service.webhook_loading_servers() == []


def test_targeted_index_waits_for_a_loading_copy_beside_a_ready_one(test_db, monkeypatch):
    """The title is ready in one library and still loading in another of the same server:
    the ready copy is indexed and the server stays pending for the other."""
    import plexapi.server as plexapi_server
    from asset_upload_fakes import _FakePlexSection, _FakePlexServerForTargeted, _SimplePlex

    sections = [
        _FakePlexSection(section_type="movie", title="Movies", guid_results=[_SimplePlex("movie", "Heat", key="7")]),
        _FakePlexSection(section_type="movie", title="4K Movies", guid_results=[_loading_plex_movie("8")]),
    ]
    monkeypatch.setattr(plexapi_server, "PlexServer", lambda url, token: _FakePlexServerForTargeted(sections))
    service = AssetUploadService(test_db)
    instances = [{"name": "P", "url": "http://p", "api_key": "t", "type": "plex"}]

    selected = {"P": [{"title": "Movies", "enabled": True}, {"title": "4K Movies", "enabled": True}]}
    index, totals = _targeted_movie_index(service, instances, selected)

    assert [t["library"] for t in totals] == ["Movies"]
    assert service.webhook_pending_servers() == service.webhook_loading_servers() == ["Plex 'P' / 4K Movies"]
    assert service.webhook_pending_instances() == ["P"]


def test_targeted_search_lines_are_not_repeated_while_a_job_waits(test_db, monkeypatch):
    """A wait looks every few seconds. A line about a library is logged again only when it
    changed, and the Found line is left to the search that follows the wait."""
    import re
    import plexapi.server as plexapi_server
    import services.asset_upload as pu
    from asset_upload_fakes import _FakePlexSection, _FakePlexServerForTargeted

    lines = []
    monkeypatch.setattr(pu, "log_info", lambda tag, msg, **kw: lines.append(("INFO", re.sub(r" in [0-9.]+s$", "", msg))))
    monkeypatch.setattr(pu, "log_debug", lambda tag, msg, **kw: lines.append(("DEBUG", re.sub(r" in [0-9.]+s$", "", msg))))
    movie = _loading_plex_movie("7")
    section = _FakePlexSection(section_type="movie", title="Movies", guid_results=[movie])
    monkeypatch.setattr(plexapi_server, "PlexServer", lambda url, token: _FakePlexServerForTargeted([section]))
    service = AssetUploadService(test_db)
    instances = [{"name": "P", "url": "http://p", "api_key": "t", "type": "plex"}]
    loading = "Plex 'P' / Movies is still loading the details of Heat (1995); leaving it alone until that finishes"

    service.quiet_targeted_logging = True
    for _ in range(3):
        _targeted_movie_index(service, instances, P_MOVIES)
    assert lines == [("DEBUG", "Targeted search: P / Movies: 1 match still loading on the server")]

    # The job's own search says why it holds off, once however often it finds the same
    service.quiet_targeted_logging = False
    _targeted_movie_index(service, instances, P_MOVIES)
    _targeted_movie_index(service, instances, P_MOVIES)
    assert lines[1:] == [("INFO", loading)]

    movie._data.set("updatedAt", "1794461217")
    service.quiet_targeted_logging = True
    _targeted_movie_index(service, instances, P_MOVIES)
    assert lines[2:] == [("DEBUG", "Targeted search: P / Movies: 1 match by id")]

    service.quiet_targeted_logging = False
    _targeted_movie_index(service, instances, P_MOVIES)
    assert lines[3:] == [("INFO", "Found Heat (1995) on Plex 'P' / Movies")]


def test_targeted_search_says_a_stale_jellyfin_file_once_per_change(test_db, monkeypatch):
    """Jellyfin still on the old file: one INFO line and its file detail, not one set per look."""
    import services.asset_upload as pu

    lines = []
    monkeypatch.setattr(pu, "log_info", lambda tag, msg, **kw: lines.append(("INFO", msg)))
    monkeypatch.setattr(pu, "log_debug", lambda tag, msg, **kw: lines.append(("DEBUG", msg)))
    _patch_jellyfin(monkeypatch)
    service = AssetUploadService(test_db)
    instances = [{"name": "J", "url": "http://j", "api_key": "k", "type": "jellyfin"}]
    selected = {"J": [{"key": "lib1", "title": "Movies", "enabled": True}]}
    service.set_expected_movie_file("/data/movies/Heat (1995)/Heat (1995) Bluray-1080p.mkv")

    _targeted_movie_index(service, instances, selected)
    first = [text for level, text in lines]
    assert first[0] == "Jellyfin 'J' / Movies still has the old file for Heat; waiting for it to scan in the new one"
    assert first[1].startswith("Old file(s): ") and len(first) == 3

    service.quiet_targeted_logging = True
    for _ in range(4):
        _targeted_movie_index(service, instances, selected)
    service.quiet_targeted_logging = False
    _targeted_movie_index(service, instances, selected)
    assert len(lines) == 3


class _FakePathlessJellyfinClient(_FakeJellyfinClient):
    def __init__(self, url, api_key, logger=None, app_version=""):
        super().__init__(url, api_key, logger=logger, app_version=app_version)
        self.movie.paths = []


def test_targeted_index_keeps_a_jellyfin_movie_without_a_path(test_db, monkeypatch):
    """No path on the item means nothing to compare, so the match is trusted."""
    import util.media_server.jellyfin as jf_mod

    monkeypatch.setattr(jf_mod, "JellyfinClient", _FakePathlessJellyfinClient)
    service = AssetUploadService(test_db)
    service.set_expected_movie_file("/data/movies/Heat (1995)/Heat (1995) Bluray-1080p.mkv")
    instances = [{"name": "J", "url": "http://j", "api_key": "k", "type": "jellyfin"}]
    selected = {"J": [{"key": "lib1", "title": "Movies", "enabled": True}]}

    _, totals = _targeted_movie_index(service, instances, selected)

    assert [t["instance"] for t in totals] == ["J"]
    assert service.webhook_pending_servers() == []
