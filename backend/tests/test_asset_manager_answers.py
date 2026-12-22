"""What the Asset Manager routes answer with, whole."""
import json

import pytest

from models.artwork_drive import ArtworkDrive
from models.drive import Drive
from models.job import Job
from models.poster_override import PosterOverride
from models.setting import Setting
from services import library_search
from services.asset_renamer import AssetRenamerService
from test_overlays_answers import _differences

BASE = "/api/posterflow"


def _store(db, **settings):
    db.add_all([Setting(key=key, value=value if isinstance(value, str) else json.dumps(value)) for key, value in settings.items()])
    db.commit()


def _stored(db, key):
    db.expire_all()
    setting = db.query(Setting).filter(Setting.key == key).first()
    return setting.value if setting else None


@pytest.fixture
def submitted(monkeypatch):
    """What the routes hand to the job queue, as (function name, arguments after the two job ids)."""
    calls = []
    monkeypatch.setattr("api.asset_manager.job_queue.submit", lambda run, *args, **_: calls.append((run.__name__, args[2:])))
    return calls


# ---------------------------------------------------------------- the border replacer


def test_starting_the_border_replacer_answers_the_job_it_queued(client, test_db, submitted, tmp_path):
    _store(test_db, poster_destination=str(tmp_path))
    started = client.post(f"{BASE}/border-replacer/run")
    job = test_db.query(Job).one()
    assert started.status_code == 200 and _differences(started.json(), {
        "success": True, "job_id": job.id, "status": "pending",
        "message": "Border replacer queued in background. Monitor progress via job status.",
    }) == []
    assert (job.job_type, job.message) == ("border_replacer", "Starting border replacer (incremental)...")
    assert submitted == [("run_border_replacer_background_job", (False, "incremental"))]


def test_the_border_replacer_runs_in_the_mode_asked_for_then_the_saved_one(client, test_db, submitted, tmp_path):
    _store(test_db, poster_destination=str(tmp_path), border_replacer_mode="full")
    for body in ({"dry_run": True}, {"mode": "incremental"}, {"mode": "everything"}):
        assert client.post(f"{BASE}/border-replacer/run", json=body).status_code == 200
    assert [arguments for _, arguments in submitted] == [(True, "full"), (False, "incremental"), (False, "incremental")]
    assert [job.message for job in test_db.query(Job).order_by(Job.id)] == [
        "Starting border replacer (full) (dry run)...", "Starting border replacer (incremental)...", "Starting border replacer (incremental)...",
    ]


def test_the_border_replacer_does_not_start_without_its_folder(client, test_db, submitted, tmp_path):
    missing = tmp_path / "gone"
    _store(test_db, poster_destination=str(missing))
    refused = client.post(f"{BASE}/border-replacer/run", json={})
    assert (refused.status_code, refused.json()) == (400, {"detail": f"Destination directory does not exist: {missing}"})
    assert submitted == [] and test_db.query(Job).count() == 0


@pytest.fixture
def overlay_folders(monkeypatch, tmp_path):
    """The user's border frames and the bundled ones, as two folders of a test's own."""
    user, bundled = tmp_path / "user", tmp_path / "bundled"
    for module in ("api.asset_manager", "services.border_replacer"):
        monkeypatch.setattr(f"{module}.USER_OVERLAY_DIR", user)
        monkeypatch.setattr(f"{module}.BUNDLED_OVERLAY_DIR", bundled)
    return user, bundled


def test_border_frames_are_listed_the_users_first_and_a_users_frame_hides_a_bundled_one_of_its_name(client, overlay_folders):
    user, bundled = overlay_folders
    assert client.get(f"{BASE}/border-replacer/overlays").json() == {"overlays": []}

    user.mkdir()
    bundled.mkdir()
    for folder, names in ((user, ("b.png", "Gold.PNG", "notes.txt")), (bundled, ("Gold.PNG", "frame.png"))):
        for name in names:
            (folder / name).write_bytes(b"png")
    listed = client.get(f"{BASE}/border-replacer/overlays")
    assert listed.status_code == 200 and _differences(listed.json(), {"overlays": [
        {"name": "Gold.PNG", "source": "user"}, {"name": "b.png", "source": "user"}, {"name": "frame.png", "source": "preset"},
    ]}) == []


def test_deleting_a_border_frame_answers_its_name_and_only_a_users_frame_goes(client, overlay_folders):
    user, bundled = overlay_folders
    user.mkdir()
    bundled.mkdir()
    (user / "b.png").write_bytes(b"png")
    (bundled / "frame.png").write_bytes(b"png")

    deleted = client.delete(f"{BASE}/border-replacer/overlays/b.png")
    assert deleted.status_code == 200 and _differences(deleted.json(), {"success": True, "deleted": "b.png"}) == []
    assert not (user / "b.png").exists()

    preset = client.delete(f"{BASE}/border-replacer/overlays/frame.png")
    assert (preset.status_code, preset.json()) == (403, {"detail": "Preset overlays cannot be deleted"})
    unknown = client.delete(f"{BASE}/border-replacer/overlays/b.png")
    assert (unknown.status_code, unknown.json()) == (404, {"detail": "Overlay not found"})
    assert (bundled / "frame.png").exists()


# ---------------------------------------------------------------- the renamer's settings


@pytest.fixture
def install(monkeypatch):
    """A container install whose default asset folder is a known one."""
    monkeypatch.setattr("api.asset_manager.DEFAULT_POSTER_DESTINATION", "/config/posters/assets")
    monkeypatch.setattr("api.asset_manager.running_in_container", lambda: True)


def test_a_fresh_install_answers_the_default_renamer_settings(client, install):
    config = client.get(f"{BASE}/config")
    assert config.status_code == 200 and _differences(config.json(), {
        "destination": "", "default_destination": "/config/posters/assets", "is_docker": True, "action_type": "copy",
        "asset_folders": True, "dry_run": False, "match_threshold": 0.8,
    }) == []


def test_saved_renamer_settings_are_answered_back(client, test_db, install, monkeypatch):
    saved = client.post(f"{BASE}/config", json={"destination": " /posters ", "action_type": "hardlink", "asset_folders": False, "dry_run": True, "match_threshold": 0.5})
    assert saved.status_code == 200 and _differences(saved.json(), {"success": True}) == []
    monkeypatch.setattr("api.asset_manager.running_in_container", lambda: False)
    # A dry run and a match threshold are not kept
    assert _differences(client.get(f"{BASE}/config").json(), {
        "destination": "/posters", "default_destination": "/config/posters/assets", "is_docker": False, "action_type": "hardlink",
        "asset_folders": False, "dry_run": False, "match_threshold": 0.8,
    }) == []
    assert (_stored(test_db, "poster_action_type"), _stored(test_db, "poster_asset_folders")) == ("hardlink", "false")

    # The flag is read whatever its case
    test_db.query(Setting).filter(Setting.key == "poster_asset_folders").update({"value": "TRUE"})
    test_db.commit()
    assert client.get(f"{BASE}/config").json()["asset_folders"] is True


def test_saving_renamer_settings_keeps_what_a_call_leaves_out_and_a_blank_folder_means_the_default(client, test_db, install):
    assert client.post(f"{BASE}/config", json={"destination_dir": "/older/name", "action_type": "move", "asset_folders": False}).json() == {"success": True}
    assert client.get(f"{BASE}/config").json()["destination"] == "/older/name"

    # Nothing sent for the folder leaves it alone, though the other two fall back to what a call sends by default
    assert client.post(f"{BASE}/config", json={}).json() == {"success": True}
    config = client.get(f"{BASE}/config").json()
    assert (config["destination"], config["action_type"], config["asset_folders"]) == ("/older/name", "copy", True)

    assert client.post(f"{BASE}/config", json={"destination": "  ", "action_type": None, "asset_folders": None}).json() == {"success": True}
    config = client.get(f"{BASE}/config").json()
    assert (config["destination"], config["action_type"], config["asset_folders"]) == ("/config/posters/assets", "copy", True)


# ---------------------------------------------------------------- the drive order


def test_a_fresh_install_has_no_drive_order_and_every_style_on(client):
    order = client.get(f"{BASE}/priority")
    assert order.status_code == 200 and _differences(order.json(), {"drive_ids": [], "enabled_styles": ["CL2K", "MM2K", "Custom"]}) == []


def test_a_saved_drive_order_is_answered_back_and_forgets_the_places_of_removed_drives(client, test_db):
    _store(test_db, poster_drive_priority_removed={"drive-9": 2})
    saved = client.post(f"{BASE}/priority", json={"drive_ids": [3, 1, 2], "enabled_styles": ["MM2K"]})
    assert saved.status_code == 200 and _differences(saved.json(), {"success": True}) == []
    assert _differences(client.get(f"{BASE}/priority").json(), {"drive_ids": [3, 1, 2], "enabled_styles": ["MM2K"]}) == []
    assert json.loads(_stored(test_db, "poster_drive_priority")) == {"drive_ids": [3, 1, 2], "enabled_styles": ["MM2K"]}
    assert json.loads(_stored(test_db, "poster_drive_priority_removed")) == {}

    assert client.post(f"{BASE}/priority", json={"drive_ids": [1]}).status_code == 422
    assert client.post(f"{BASE}/priority", json={"enabled_styles": []}).status_code == 422


def test_a_drive_order_kept_without_its_parts_is_answered_with_the_defaults(client, test_db):
    _store(test_db, poster_drive_priority={})
    assert _differences(client.get(f"{BASE}/priority").json(), {"drive_ids": [], "enabled_styles": ["CL2K", "MM2K", "Custom"]}) == []


# ---------------------------------------------------------------- poster and artwork picks


def _drives(db, tmp_path):
    posters, artwork = tmp_path / "cl", tmp_path / "art"
    posters.mkdir()
    artwork.mkdir()
    db.add(Drive(name="CL Drive", drive_id="cl-1", style_type="CL2K", subscribed=True, custom_path=str(posters)))
    db.add(ArtworkDrive(name="Art A", drive_id="art-a", subscribed=True, custom_path=str(artwork)))
    db.commit()
    return posters, artwork


def test_a_pick_is_answered_as_it_is_kept_and_listed_in_the_order_made(client, test_db, tmp_path):
    _drives(test_db, tmp_path)
    season = {"media_type": "show", "tmdb_id": 77, "tvdb_id": 81189, "imdb_id": "tt0903747", "title": "Show One", "year": 2020, "scope": "slot", "season": 1, "drive_id": "cl-1"}
    made = client.post(f"{BASE}/overrides", json=season)
    kept = {**season, "id": made.json()["id"], "domain": "poster", "slot": None, "file": None}
    assert made.status_code == 200 and _differences(made.json(), kept) == []

    whole_set = client.post(f"{BASE}/overrides", json={"media_type": "collection", "title": "Alien Collection", "scope": "set", "season": 3, "slot": "logo", "drive_id": "cl-1"})
    # A pick of the whole set keeps no season, and a poster pick no artwork slot
    kept_set = {
        "id": whole_set.json()["id"], "media_type": "collection", "tmdb_id": None, "tvdb_id": None, "imdb_id": None, "title": "Alien Collection",
        "year": None, "domain": "poster", "scope": "set", "season": None, "slot": None, "drive_id": "cl-1", "file": None,
    }
    assert _differences(whole_set.json(), kept_set) == []

    listed = client.get(f"{BASE}/overrides")
    assert listed.status_code == 200 and _differences(listed.json(), [kept, kept_set]) == []


def test_a_pick_for_the_same_place_moves_the_one_there(client, test_db, tmp_path):
    posters, _ = _drives(test_db, tmp_path)
    test_db.add(Drive(name="MM Drive", drive_id="mm-1", style_type="MM2K", subscribed=True, custom_path=str(tmp_path / "mm")))
    test_db.commit()
    (posters / "Show One (2020)").mkdir()
    file = posters / "Show One (2020)" / "Season01.jpg"
    file.write_bytes(b"jpg")
    season = {"media_type": "show", "tmdb_id": 77, "title": "Show One", "year": 2020, "scope": "slot", "season": 1, "drive_id": "cl-1"}

    first = client.post(f"{BASE}/overrides", json=season).json()
    by_file = client.post(f"{BASE}/overrides", json={**season, "title": "Renamed since", "file": str(file)}).json()
    # The file comes back as its whole path, and is kept as its place inside the drive's folder
    assert _differences(by_file, {**first, "file": str(file)}) == []
    assert test_db.query(PosterOverride).one().file == "Show One (2020)/Season01.jpg"

    moved = client.post(f"{BASE}/overrides", json={**season, "drive_id": "mm-1"}).json()
    assert _differences(moved, {**first, "drive_id": "mm-1"}) == []

    # With no TMDB id on either side, the same title and year is the same title
    other_season = client.post(f"{BASE}/overrides", json={**season, "season": 2}).json()
    untagged = {"media_type": "movie", "title": " heat ", "year": 1995, "scope": "slot", "drive_id": "cl-1"}
    heat = client.post(f"{BASE}/overrides", json=untagged).json()
    again = client.post(f"{BASE}/overrides", json={**untagged, "title": "Heat", "drive_id": "mm-1"}).json()
    assert (other_season["id"] != first["id"], again["id"], again["title"], again["drive_id"]) == (True, heat["id"], " heat ", "mm-1")
    assert [pick["id"] for pick in client.get(f"{BASE}/overrides").json()] == [first["id"], other_season["id"], heat["id"]]


def test_a_pick_for_another_place_of_the_same_title_is_kept_beside_the_first(client, test_db, tmp_path):
    _drives(test_db, tmp_path)
    heat = {"media_type": "movie", "title": "Heat", "year": 1995, "scope": "slot", "drive_id": "cl-1"}
    logo = {**heat, "domain": "artwork", "slot": "logo", "drive_id": "art-a"}

    def made(**body):
        return client.post(f"{BASE}/overrides", json=body).json()["id"]

    picks = [
        made(**heat),
        made(**{**heat, "year": 1972}),
        made(**{**heat, "media_type": "collection"}),
        made(**{**heat, "scope": "set"}),
        made(**{**heat, "domain": "artwork", "scope": "set", "drive_id": "art-a"}),
        made(**logo),
        made(**{**logo, "slot": "background"}),
    ]
    assert len(set(picks)) == 7
    assert [made(**heat), made(**logo)] == [picks[0], picks[5]]
    assert test_db.query(PosterOverride).count() == 7


def test_an_artwork_pick_keeps_its_slot_and_an_episodes_card_its_file(client, test_db, tmp_path):
    _, artwork = _drives(test_db, tmp_path)
    card = artwork / "Show One (2020)" / "S01E02.jpg"
    card.parent.mkdir()
    card.write_bytes(b"jpg")
    logo = client.post(f"{BASE}/overrides", json={"media_type": "movie", "title": "Heat", "year": 1995, "domain": "artwork", "scope": "slot", "slot": "logo", "season": 4, "drive_id": "art-a"})
    assert logo.status_code == 200 and _differences(logo.json(), {
        "id": logo.json()["id"], "media_type": "movie", "tmdb_id": None, "tvdb_id": None, "imdb_id": None, "title": "Heat", "year": 1995,
        "domain": "artwork", "scope": "slot", "season": None, "slot": "logo", "drive_id": "art-a", "file": None,
    }) == []
    episode = client.post(f"{BASE}/overrides", json={"media_type": "show", "tmdb_id": 77, "title": "Show One", "year": 2020, "domain": "artwork", "scope": "slot", "slot": "S01E02", "drive_id": "art-a", "file": str(card)})
    assert _differences(episode.json(), {
        "id": episode.json()["id"], "media_type": "show", "tmdb_id": 77, "tvdb_id": None, "imdb_id": None, "title": "Show One", "year": 2020,
        "domain": "artwork", "scope": "slot", "season": None, "slot": "S01E02", "drive_id": "art-a", "file": str(card),
    }) == []


def test_a_pick_that_cannot_be_kept_is_refused(client, test_db, tmp_path):
    posters, artwork = _drives(test_db, tmp_path)
    outside = tmp_path / "elsewhere.jpg"
    outside.write_bytes(b"jpg")
    card = artwork / "S01E02.jpg"
    card.write_bytes(b"jpg")
    poster = {"media_type": "show", "title": "Show One", "year": 2020, "scope": "slot", "drive_id": "cl-1"}
    art = {**poster, "domain": "artwork", "slot": "logo", "drive_id": "art-a"}

    def refused(**body):
        answer = client.post(f"{BASE}/overrides", json=body)
        return answer.status_code, answer.json()["detail"]

    assert refused(**{**poster, "scope": "all"}) == (400, "scope must be 'slot' or 'set'")
    assert refused(**{**poster, "media_type": "episode"}) == (400, "media_type must be movie, show or collection")
    assert refused(**{**poster, "domain": "cards"}) == (400, "domain must be 'poster' or 'artwork'")
    assert refused(**{**poster, "drive_id": "art-a"}) == (404, "Unknown drive")
    assert refused(**{**art, "drive_id": "cl-1"}) == (404, "Unknown artwork drive")
    assert refused(**{**art, "slot": "banner"}) == (400, "slot must be logo, background, square or an episode like S01E01")
    assert refused(**{**art, "slot": "S01E02"}) == (400, "an episode card is pinned as one file to one episode of a show")
    assert refused(**{**art, "media_type": "movie", "slot": "S01E02", "file": str(card)}) == (400, "an episode card is pinned as one file to one episode of a show")
    assert refused(**{**poster, "scope": "set", "file": str(outside)}) == (400, "file picks apply to one slot (poster, season or artwork piece)")
    assert refused(**{**poster, "file": str(outside)}) == (400, "File is not inside that drive's folder")
    assert refused(**{**poster, "file": str(posters / "missing.jpg")}) == (404, "File not found on that drive")
    assert client.post(f"{BASE}/overrides", json={"title": "Show One", "drive_id": "cl-1"}).status_code == 422
    assert test_db.query(PosterOverride).count() == 0


def test_removing_a_pick_answers_that_it_went(client, test_db, tmp_path):
    _drives(test_db, tmp_path)
    made = client.post(f"{BASE}/overrides", json={"media_type": "movie", "title": "Heat", "year": 1995, "scope": "slot", "drive_id": "cl-1"}).json()
    removed = client.delete(f"{BASE}/overrides/{made['id']}")
    assert removed.status_code == 200 and _differences(removed.json(), {"success": True}) == []
    again = client.delete(f"{BASE}/overrides/{made['id']}")
    assert (again.status_code, again.json()) == (404, {"detail": "Override not found"})
    assert client.get(f"{BASE}/overrides").json() == []


# ---------------------------------------------------------------- the library search


@pytest.fixture
def library(monkeypatch):
    """The titles the renamer places for, and each time they were fetched."""
    library_search.clear_cache()
    fetched = []
    media = {
        "movies": [
            {"type": "movies", "title": "Heat", "year": 1995, "tmdb_id": 949, "imdb_id": "tt0113277", "instance": "Radarr", "poster_url": "https://image.example/heat.jpg"},
            {"type": "movies", "title": "Dead Heat", "year": 1988, "tmdb_id": 26171, "source": "Plex (Movies)", "thumb_url": "/api/thumb/26171"},
        ],
        "shows": [{
            "type": "shows", "title": "Breaking Bad", "year": 2008, "tvdb_id": 81189, "tmdb_id_ref": 1396, "imdb_id": "tt0903747",
            "instance": "Sonarr", "alternate_titles": ["Br Ba"], "seasons": [{"season_number": 1}, {"season_number": 0}, {"season_number": 2}],
        }],
        "collections": [{"type": "collections", "title": "Heat Collection", "year": None}],
    }

    def fetch(self, log_tag=None, setting_key=None):
        fetched.append(setting_key)
        return media

    monkeypatch.setattr(AssetRenamerService, "get_media_from_instances", fetch)
    yield fetched
    library_search.clear_cache()


def test_a_library_search_answers_each_title_with_its_ids_seasons_and_source(client, library):
    found = client.get(f"{BASE}/library-search", params={"q": "heat"})
    assert found.status_code == 200 and _differences(found.json(), {"query": "heat", "count": 3, "total": 4, "items": [
        {
            "media_type": "movie", "title": "Heat", "year": 1995, "tmdb_id": 949, "tvdb_id": None, "imdb_id": "tt0113277", "seasons": [],
            "source": "Radarr", "poster_url": "https://image.example/heat.jpg", "thumb_url": None,
        },
        {
            "media_type": "collection", "title": "Heat Collection", "year": None, "tmdb_id": None, "tvdb_id": None, "imdb_id": None, "seasons": [],
            "source": "", "poster_url": None, "thumb_url": None,
        },
        {
            "media_type": "movie", "title": "Dead Heat", "year": 1988, "tmdb_id": 26171, "tvdb_id": None, "imdb_id": None, "seasons": [],
            "source": "Plex (Movies)", "poster_url": None, "thumb_url": "/api/thumb/26171",
        },
    ]}) == []
    show = client.get(f"{BASE}/library-search", params={"q": "Breaking Bad (2008) {tvdb-81189} - Season 2"}).json()
    assert _differences(show, {"query": "Breaking Bad (2008) {tvdb-81189} - Season 2", "count": 1, "total": 4, "items": [{
        "media_type": "show", "title": "Breaking Bad", "year": 2008, "tmdb_id": 1396, "tvdb_id": 81189, "imdb_id": "tt0903747", "seasons": [0, 1, 2],
        "source": "Sonarr", "poster_url": None, "thumb_url": None,
    }]}) == []


def test_a_library_search_with_no_words_counts_the_library_and_a_refresh_fetches_it_again(client, library):
    assert _differences(client.get(f"{BASE}/library-search").json(), {"query": "", "count": 0, "total": 4, "items": []}) == []
    assert client.get(f"{BASE}/library-search", params={"q": "a", "limit": 0}).json()["count"] == 1
    assert client.get(f"{BASE}/library-search", params={"q": "a", "limit": 2}).json()["count"] == 2
    assert library == ["asset_renamer_libraries"]
    assert client.get(f"{BASE}/library-search", params={"q": "nothing like it", "refresh": "true"}).json()["items"] == []
    assert library == ["asset_renamer_libraries", "asset_renamer_libraries"]


def test_a_library_search_answers_200_titles_at_most(client, monkeypatch):
    library_search.clear_cache()
    movies = [{"type": "movies", "title": f"Part {number}", "year": 2000, "tmdb_id": number} for number in range(1, 206)]
    monkeypatch.setattr(AssetRenamerService, "get_media_from_instances", lambda self, log_tag=None, setting_key=None: {"movies": movies})
    try:
        found = client.get(f"{BASE}/library-search", params={"q": "part", "limit": 999}).json()
        assert (found["count"], len(found["items"]), found["total"]) == (200, 200, 205)
    finally:
        library_search.clear_cache()


def test_a_library_search_that_cannot_read_the_library_says_so(client, monkeypatch):
    library_search.clear_cache()

    def fails(self, log_tag=None, setting_key=None):
        raise RuntimeError("no server")

    monkeypatch.setattr(AssetRenamerService, "get_media_from_instances", fails)
    failed = client.get(f"{BASE}/library-search", params={"q": "heat"})
    assert (failed.status_code, failed.json()) == (500, {"detail": "Library search failed"})
