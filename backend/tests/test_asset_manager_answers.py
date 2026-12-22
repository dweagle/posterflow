"""What the Asset Manager routes answer with, whole."""
import copy
import json
from datetime import datetime, timedelta, timezone

import pytest

from models.artwork_drive import ArtworkDrive
from models.drive import Drive
from models.job import Job
from models.manual_media import ManualMediaEntry
from models.poster import Poster
from models.poster_override import PosterOverride
from models.setting import Setting
from models.workflow import Workflow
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


# ---------------------------------------------------------------- the last rename's stats

POSTER_ROW = {
    "title": "Heat", "year": 1995, "type": "movie", "season": None, "tmdb_id": 949, "tvdb_id": None, "imdb_id": "tt0113277",
    "poster_url": "https://image.example/heat.jpg", "available": True, "drive_id": "d2", "file": "/drives/MM2K/Two/Heat (1995).jpg",
}
SEASON_ROW = {
    "title": "Dark", "year": 2017, "type": "show", "season": 2, "tmdb_id": 70523, "tvdb_id": 334824, "imdb_id": None,
    "poster_url": None, "available": False, "file": "/drives/MM2K/Two/Dark (2017) - Season 2.jpg",
}
LOGO_ROW = {
    "title": "Alien Collection", "year": None, "type": "collection", "season": None, "slot": "logo", "tmdb_id": 8091, "tvdb_id": None,
    "imdb_id": None, "poster_url": None, "available": None, "file": "/art/One/Alien Collection/logo.png",
}
CARDS_ROW = {
    "title": "Dark", "year": 2017, "type": "show", "season": 1, "tmdb_id": 70523, "tvdb_id": 334824, "imdb_id": "tt5753856",
    "poster_url": None, "available": True, "folder": "/art/One/Dark (2017)", "cards": {"S01E01": "S01E01.jpg", "S01E02": "S01E02.png"},
}
RENAMED = {
    "total_assets": 9, "total_media": 7, "total_matched": 2, "already_placed": 1, "movies": 1, "shows": 3, "collections": 4, "artwork": 3,
    "artwork_by_media": {"movies": 0, "shows": 2, "collections": 1}, "artwork_by_type": {"logo": 1, "card": 2}, "artwork_matched": 3,
    "style_counts": {"CL2K": 1, "MM2K": 1},
    "style_fallbacks": {"MM2K": [POSTER_ROW]},
    "drive_usage": [
        {"drive_id": "d1", "name": "Drive One", "style": "CL2K", "count": 1, "outranked": 0},
        {"drive_id": "d2", "name": "Two", "style": "Custom", "count": 1, "outranked": 1},
    ],
    "drive_outranked": {"d2": [SEASON_ROW]},
    "artwork_drive_usage": [{"drive_id": "a1", "name": "Art One", "count": 3, "outranked": 1}],
    "artwork_drive_items": {"a1": [LOGO_ROW, CARDS_ROW]},
    "artwork_drive_outranked": {"a1": [LOGO_ROW]},
}
NO_ITEMS = {"style_fallbacks": {}, "drive_outranked": {}, "artwork_drive_items": {}, "artwork_drive_outranked": {}}


def test_the_rename_stats_answer_the_last_renames_counts_beside_the_drives_files(client, test_db):
    test_db.add_all([
        Drive(name="One", display_name="Drive One", drive_id="d1", style_type="CL2K", subscribed=True, last_synced=datetime(2031, 5, 4, 3, 2, 1, tzinfo=timezone.utc)),
        Drive(name="Two", drive_id="d2", style_type="MM2K", subscribed=True, last_synced=datetime(2031, 5, 5, 6, 7, 8, tzinfo=timezone.utc)),
        Drive(name="Off", drive_id="d3", style_type="MM2K", subscribed=False, last_synced=datetime(2031, 6, 1, tzinfo=timezone.utc)),
        Drive(name="New", drive_id="d4", style_type="CL2K", subscribed=True),
        *(Poster(drive_id=drive, file_name=f"{name}.jpg", file_path=f"/p/{name}.jpg") for drive, name in (("d1", "a"), ("d1", "b"), ("d2", "c"), ("d3", "d"))),
    ])
    _store(test_db, asset_renamer_stats=RENAMED)
    stats = client.get(f"{BASE}/stats")
    assert stats.status_code == 200 and _differences(stats.json(), {
        "total_posters": 3, "matched_posters": 2, "unmatched_posters": 1, "collections": 4, "movies": 1, "shows": 3,
        "last_scan": "2031-05-05T06:07:08+00:00", "style_counts": {"CL2K": 1, "MM2K": 1},
        "drive_usage": RENAMED["drive_usage"], "artwork_drive_usage": RENAMED["artwork_drive_usage"],
    }) == []


def test_the_rename_stats_before_any_rename_count_the_files_in_the_renamers_folder(client, test_db, tmp_path):
    for name in ("Alien Collection/poster.jpg", "Heat (1995)/poster.png", "Heat (1995)/notes.txt", "Heat (1995)/extra.webp", "Dark (2017)/poster.jpg", "Dark (2017)/Season 1/Season01.jpeg"):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_bytes(b"x")
    _store(test_db, poster_destination=str(tmp_path))
    counted = {
        "total_posters": 0, "matched_posters": 4, "unmatched_posters": 0, "collections": 1, "movies": 1, "shows": 2,
        "last_scan": None, "style_counts": {}, "drive_usage": [], "artwork_drive_usage": [],
    }
    assert _differences(client.get(f"{BASE}/stats").json(), counted) == []
    # Stats that cannot be read count nothing, and the folder is not looked at
    _store(test_db, asset_renamer_stats="{not json")
    assert _differences(client.get(f"{BASE}/stats").json(), {**counted, "matched_posters": 0, "collections": 0, "movies": 0, "shows": 0}) == []


def test_a_fresh_install_has_no_rename_stats(client):
    assert _differences(client.get(f"{BASE}/stats").json(), {
        "total_posters": 0, "matched_posters": 0, "unmatched_posters": 0, "collections": 0, "movies": 0, "shows": 0,
        "last_scan": None, "style_counts": {}, "drive_usage": [], "artwork_drive_usage": [],
    }) == []
    assert _differences(client.get(f"{BASE}/stats/items").json(), NO_ITEMS) == []


def test_the_rename_stats_items_are_the_four_lists_as_the_rename_kept_them(client, test_db):
    _store(test_db, asset_renamer_stats=RENAMED)
    items = client.get(f"{BASE}/stats/items")
    assert items.status_code == 200 and _differences(items.json(), {
        "style_fallbacks": {"MM2K": [POSTER_ROW]}, "drive_outranked": {"d2": [SEASON_ROW]},
        "artwork_drive_items": {"a1": [LOGO_ROW, CARDS_ROW]}, "artwork_drive_outranked": {"a1": [LOGO_ROW]},
    }) == []


def test_rename_stats_kept_by_an_earlier_version_are_answered_as_kept(client, test_db):
    # 0.2.4 kept a row's title, year, type and season; ids, picture and availability came with 0.9.0, the drive and the file with 0.14
    first, with_ids = {"title": "Heat", "year": 1995, "type": "movie", "season": None}, {key: value for key, value in POSTER_ROW.items() if key not in ("drive_id", "file")}
    _store(test_db, asset_renamer_stats={
        "total_matched": 2, "movies": 2, "shows": 0, "collections": 0, "style_counts": {"MM2K": 2}, "style_fallbacks": {"MM2K": [first, with_ids]},
        "artwork_drive_items": {"a1": [{key: value for key, value in LOGO_ROW.items() if key != "file"}]},
    })
    stats = client.get(f"{BASE}/stats").json()
    assert (stats["matched_posters"], stats["style_counts"], stats["drive_usage"], stats["artwork_drive_usage"]) == (2, {"MM2K": 2}, [], [])
    assert _differences(client.get(f"{BASE}/stats/items").json(), {
        **NO_ITEMS, "style_fallbacks": {"MM2K": [first, with_ids]},
        "artwork_drive_items": {"a1": [{key: value for key, value in LOGO_ROW.items() if key != "file"}]},
    }) == []


@pytest.mark.parametrize("kept", ["{not json", "[1, 2]", '"text"', ""])
def test_rename_stats_that_are_no_map_have_no_items(client, test_db, kept):
    _store(test_db, asset_renamer_stats=kept)
    assert _differences(client.get(f"{BASE}/stats/items").json(), NO_ITEMS) == []


# ---------------------------------------------------------------- unmatched titles

NOTHING_COUNTED = {"total": 0, "unmatched": 0, "percent_complete": 100.0}
NO_UNMATCHED = {
    "summary": {
        "movies": {**NOTHING_COUNTED, "released": 0, "unreleased": 0}, "shows": {**NOTHING_COUNTED, "continuing": 0, "upcoming": 0},
        "seasons": NOTHING_COUNTED, "collections": NOTHING_COUNTED, "grand_total": NOTHING_COUNTED, "by_library": {},
    },
    "unmatched": {"movies": [], "shows": [], "collections": []},
    "last_run": None,
}
FROM_THE_LIBRARY = {
    "tmdb_id": 949, "tvdb_id": None, "imdb_id": "tt0113277", "poster_url": "https://image.example/heat.jpg", "thumb_url": None,
    "available": True, "source": None, "added": "2030-01-02T03:04:05Z", "release_date": "1995-12-15",
}
HEAT = {"title": "Heat", "year": 1995, "instance": "Radarr", **FROM_THE_LIBRARY}
RONIN = {
    "title": "Ronin", "year": 1998, "instance": "Plex (Movies)", **FROM_THE_LIBRARY, "tmdb_id": 8195, "imdb_id": None, "poster_url": None,
    "thumb_url": "/api/thumb/8195", "available": False, "source": "plex", "added": None, "release_date": None,
    "attention": {"reason": "yearless_folder", "folder": "Ronin", "message": "A poster is placed in 'Ronin', but the folder has no (year)."},
}
DARK = {
    "title": "Dark", "year": 2017, "missing_seasons": [2, 3], "missing_main_poster": True, "instance": "Sonarr",
    **FROM_THE_LIBRARY, "tmdb_id": 70523, "tvdb_id": 334824, "imdb_id": "tt5753856",
}
LOST = {**DARK, "title": "Lost", "year": 2004, "missing_seasons": [6], "missing_main_poster": False, "tmdb_id": None, "tvdb_id": 73739, "imdb_id": None}
ALIEN = {"title": "Alien Collection", "year": None, "instance": "Plex (Movies)", **FROM_THE_LIBRARY, "tmdb_id": 8091, "imdb_id": None, "available": None, "release_date": None}


def _counted(total, unmatched, **more):
    return {"total": total, "unmatched": unmatched, "percent_complete": (total - unmatched) / total * 100 if total else 100.0, **more}


def _unmatched_posters():
    return {
        "summary": {
            "movies": _counted(10, 2, released=9, unreleased=1, attention=1), "shows": _counted(4, 1, continuing=3, upcoming=1, attention=0),
            "seasons": _counted(20, 3), "collections": _counted(2, 1, attention=0), "grand_total": _counted(36, 7, attention=1),
            "by_library": {
                "Radarr": {"movies": _counted(6, 1)}, "Sonarr": {"shows": _counted(4, 1)},
                "Plex (Movies)": {"movies": _counted(4, 1), "collections": _counted(2, 1, library_type="movie")},
            },
        },
        "unmatched": {"movies": [HEAT, RONIN], "shows": [DARK, LOST], "collections": [ALIEN]},
        "last_run": "2031-05-05T06:07:08.123456+00:00",
    }


def test_a_fresh_install_has_nothing_unmatched(client):
    assert _differences(client.get(f"{BASE}/unmatched-stats").json(), NO_UNMATCHED) == []
    assert _differences(client.get(f"{BASE}/artwork-unmatched-stats").json(), {
        "logo": NO_UNMATCHED, "background": NO_UNMATCHED, "squareart": NO_UNMATCHED, "card": NO_UNMATCHED, "last_run": None,
    }) == []
    assert _differences(client.get(f"{BASE}/unmatched-ignore-items").json(), {"items": []}) == []


def test_the_unmatched_titles_are_answered_as_the_last_detection_kept_them(client, test_db):
    _store(test_db, poster_unmatched_stats=_unmatched_posters())
    kept = client.get(f"{BASE}/unmatched-stats")
    assert kept.status_code == 200 and _differences(kept.json(), _unmatched_posters()) == []


def test_an_ignored_title_leaves_the_unmatched_titles_and_their_counts(client, test_db):
    _store(test_db, poster_unmatched_stats=_unmatched_posters(), unmatched_ignore_items=[
        {"media_type": "movie", "title": "Something else", "year": None, "tmdb_id": 8195, "tvdb_id": None, "imdb_id": None},
        {"media_type": "show", "title": "dark (2017)", "year": None, "tmdb_id": None, "tvdb_id": None, "imdb_id": None},
        {"media_type": "collection", "title": "Alien Collection", "year": 1979, "tmdb_id": None, "tvdb_id": None, "imdb_id": None},
        # A show's number never hides a movie
        {"media_type": "show", "title": "Heat", "year": 1995, "tmdb_id": 949, "tvdb_id": None, "imdb_id": None},
    ])
    left = _unmatched_posters()
    left["unmatched"] = {"movies": [HEAT], "shows": [LOST], "collections": []}
    left["summary"].update(
        movies=_counted(9, 1, released=9, unreleased=1, attention=1), shows=_counted(3, 0, continuing=3, upcoming=1, attention=0),
        seasons=_counted(18, 1), collections=_counted(1, 0, attention=0), grand_total=_counted(31, 2, attention=1),
    )
    left["summary"]["by_library"].update({
        "Sonarr": {"shows": _counted(3, 0)}, "Plex (Movies)": {"movies": _counted(3, 0), "collections": _counted(1, 0, library_type="movie")},
    })
    assert _differences(client.get(f"{BASE}/unmatched-stats").json(), left) == []


def test_unmatched_titles_kept_by_an_earlier_version_are_answered_as_kept(client, test_db):
    # The first release kept a title, its year and where it is listed; ids and the rest came later, and so did the counts that need attention
    kept = _unmatched_posters()
    kept["unmatched"] = {
        "movies": [{"title": "Heat", "year": 1995, "instance": "Radarr"}],
        "shows": [{"title": "Dark", "year": 2017, "missing_seasons": [2], "missing_main_poster": False, "instance": "Sonarr", "tmdb_id": None, "tvdb_id": 334824, "imdb_id": None, "poster_url": None, "available": True}],
        "collections": [],
    }
    for group in ("movies", "shows", "collections", "grand_total"):
        del kept["summary"][group]["attention"]
    _store(test_db, poster_unmatched_stats=kept)
    assert _differences(client.get(f"{BASE}/unmatched-stats").json(), kept) == []


def _unmatched_artwork():
    cards = copy.deepcopy(NO_UNMATCHED)
    cards["summary"].update(shows=_counted(3, 2, continuing=0, upcoming=0), episodes=_counted(40, 5), grand_total=_counted(40, 5))
    cards["summary"]["by_library"] = {"Sonarr": {"shows": _counted(3, 2), "episodes": _counted(40, 5)}}
    cards["unmatched"]["shows"] = [
        {**DARK, "missing_seasons": [], "missing_main_poster": False, "missing_episodes": ["S01E01", "S02E03"], "episode_count": 26},
        {**LOST, "missing_seasons": [], "missing_episodes": ["S06E01", "S06E02", "S06E03"], "episode_count": 14},
    ]
    logos = copy.deepcopy(NO_UNMATCHED)
    logos["summary"].update(movies=_counted(10, 1, released=9, unreleased=1), shows=_counted(4, 1, continuing=3, upcoming=1), grand_total=_counted(14, 2))
    logos["summary"]["by_library"] = {"Radarr": {"movies": _counted(10, 1)}, "Sonarr": {"shows": _counted(4, 1)}}
    logos["unmatched"].update(movies=[HEAT], shows=[{**DARK, "missing_seasons": []}])
    at = "2031-05-05T06:07:08.123456+00:00"
    return {
        "logo": {**logos, "last_run": at}, "background": copy.deepcopy(NO_UNMATCHED), "squareart": copy.deepcopy(NO_UNMATCHED),
        "card": {**cards, "last_run": at}, "last_run": at,
    }


def test_the_titles_without_artwork_are_answered_as_the_last_detection_kept_them(client, test_db):
    _store(test_db, artwork_unmatched_stats=_unmatched_artwork())
    kept = client.get(f"{BASE}/artwork-unmatched-stats")
    assert kept.status_code == 200 and _differences(kept.json(), _unmatched_artwork()) == []
    # Episode cards are listed once a detection has looked for them
    without_cards = {name: result for name, result in _unmatched_artwork().items() if name != "card"}
    _store_again(test_db, "artwork_unmatched_stats", without_cards)
    assert _differences(client.get(f"{BASE}/artwork-unmatched-stats").json(), without_cards) == []


def _store_again(db, key, value):
    db.query(Setting).filter(Setting.key == key).update({"value": json.dumps(value)})
    db.commit()


def test_an_ignored_show_leaves_every_kind_of_artwork_with_its_episodes(client, test_db):
    _store(test_db, artwork_unmatched_stats=_unmatched_artwork(), unmatched_ignore_items=[
        {"media_type": "show", "title": "Dark", "year": 2017, "tmdb_id": None, "tvdb_id": 334824, "imdb_id": None},
    ])
    left = _unmatched_artwork()
    left["logo"]["unmatched"]["shows"] = []
    left["logo"]["summary"].update(shows=_counted(3, 0, continuing=3, upcoming=1), grand_total=_counted(13, 1))
    left["logo"]["summary"]["by_library"]["Sonarr"] = {"shows": _counted(3, 0)}
    left["card"]["unmatched"]["shows"] = left["card"]["unmatched"]["shows"][1:]
    left["card"]["summary"].update(shows=_counted(2, 1, continuing=0, upcoming=0), episodes=_counted(14, 3), grand_total=_counted(14, 3))
    left["card"]["summary"]["by_library"]["Sonarr"] = {"shows": _counted(2, 1), "episodes": _counted(14, 3)}
    assert _differences(client.get(f"{BASE}/artwork-unmatched-stats").json(), left) == []


# ---------------------------------------------------------------- the titles hidden from unmatched


def test_hiding_a_title_answers_the_whole_list_and_a_title_is_listed_once(client, test_db):
    heat = {"media_type": "movie", "title": "Heat", "year": 1995, "tmdb_id": 949, "tvdb_id": None, "imdb_id": "tt0113277"}
    dark = {"media_type": "show", "title": "Dark", "year": None, "tmdb_id": None, "tvdb_id": None, "imdb_id": None}
    added = client.post(f"{BASE}/unmatched-ignore-items", json={**heat, "title": "  Heat "})
    assert added.status_code == 200 and _differences(added.json(), {"items": [heat]}) == []
    assert _differences(client.post(f"{BASE}/unmatched-ignore-items", json={"media_type": "show", "title": "Dark"}).json(), {"items": [heat, dark]}) == []
    # The same title again, by its id or by its name, adds nothing
    for again in ({"media_type": "movie", "title": "Heat (Director's Cut)", "tmdb_id": 949}, {"media_type": "show", "title": "dark (2017)", "year": 2017}):
        assert _differences(client.post(f"{BASE}/unmatched-ignore-items", json=again).json(), {"items": [heat, dark]}) == []
    assert _differences(client.get(f"{BASE}/unmatched-ignore-items").json(), {"items": [heat, dark]}) == []
    assert json.loads(_stored(test_db, "unmatched_ignore_items")) == [heat, dark]


def test_showing_a_title_again_answers_what_is_left_hidden(client, test_db):
    heat = {"media_type": "movie", "title": "Heat", "year": 1995, "tmdb_id": 949, "tvdb_id": None, "imdb_id": None}
    alien = {"media_type": "collection", "title": "Alien Collection", "year": None, "tmdb_id": None, "tvdb_id": None, "imdb_id": None}
    _store(test_db, unmatched_ignore_items=[heat, alien])
    # A movie's number does not show a collection again, and a title not hidden changes nothing
    for other in ({"media_type": "collection", "title": "Heat", "tmdb_id": 949}, {"media_type": "show", "title": "Lost"}):
        assert _differences(client.post(f"{BASE}/unmatched-ignore-items/remove", json=other).json(), {"items": [heat, alien]}) == []
    shown = client.post(f"{BASE}/unmatched-ignore-items/remove", json={"media_type": "movie", "title": "Another name", "tmdb_id": 949})
    assert shown.status_code == 200 and _differences(shown.json(), {"items": [alien]}) == []
    assert json.loads(_stored(test_db, "unmatched_ignore_items")) == [alien]


def test_a_hidden_title_of_no_known_kind_is_refused(client):
    for route in ("unmatched-ignore-items", "unmatched-ignore-items/remove"):
        assert client.post(f"{BASE}/{route}", json={"media_type": "series", "title": "Dark"}).status_code == 422
        assert client.post(f"{BASE}/{route}", json={"media_type": "movie"}).status_code == 422


# ---------------------------------------------------------------- detection


def test_starting_detection_answers_the_job_it_queued(client, test_db, submitted, tmp_path):
    _store(test_db, poster_destination=str(tmp_path))
    started = client.post(f"{BASE}/detect-unmatched")
    job = test_db.query(Job).one()
    assert started.status_code == 200 and _differences(started.json(), {
        "success": True, "job_id": job.id, "status": "pending",
        "message": "Unmatched detection queued in background. Monitor progress via job status.",
    }) == []
    assert (job.job_type, job.message, job.status) == ("unmatched_assets", "Starting unmatched detection...", "pending")
    assert submitted == [("run_unmatched_detection_background_job", ())]


def test_detection_does_not_start_without_the_renamers_folder(client, test_db, submitted, tmp_path):
    missing = tmp_path / "gone"
    _store(test_db, poster_destination=str(missing))
    refused = client.post(f"{BASE}/detect-unmatched")
    assert (refused.status_code, refused.json()) == (400, {
        "detail": f"Destination directory does not exist: {missing}. Run 'Rename Posters' first to create organized posters.",
    })
    assert submitted == [] and test_db.query(Job).count() == 0


# ---------------------------------------------------------------- the match report


def test_asking_for_a_match_report_answers_the_job_it_queued(client, test_db, submitted):
    row = {"media_type": "shows", "title": "Dark", "year": 2017, "tvdb_id": 334824, "missing_seasons": [2], "missing_main": True}
    started = client.post(f"{BASE}/unmatched-match-report", json=row)
    job = test_db.query(Job).one()
    assert started.status_code == 200 and _differences(started.json(), {
        "success": True, "job_id": job.id, "status": "pending", "message": "Match report queued in background.",
    }) == []
    assert (job.job_type, job.message, job.status) == ("match_report", "Match report queued for Dark (2017)", "pending")
    assert submitted == [("run_match_report_background_job", ({**row, "tmdb_id": None, "imdb_id": None, "artwork_type": None},))]


def test_a_match_report_is_asked_for_one_row_of_a_known_group_and_kind_of_artwork(client, submitted):
    for row in ({"media_type": "show", "title": "Dark"}, {"media_type": "shows"}, {"media_type": "shows", "title": "Dark", "artwork_type": "card"}):
        assert client.post(f"{BASE}/unmatched-match-report", json=row).status_code == 422
    assert client.post(f"{BASE}/unmatched-match-report", json={"media_type": "collections", "title": "Alien Collection", "artwork_type": "squareart"}).status_code == 200
    assert submitted[0][1][0]["artwork_type"] == "squareart"


class _Found:
    def __init__(self, title, year=None, **ids):
        self.title, self.year, self.provider_ids = title, year, ids


class _Section:
    def __init__(self, key, kind, title):
        self.key, self.type, self.title = key, kind, title


class _Server:
    """A media server with one show library, and what it finds there."""

    def __init__(self, found=None, by_title=None, collections=()):
        self.found, self.by_title, self.collections = found, by_title, collections

    def get_libraries(self):
        return [_Section("1", "movie", "Movies"), _Section("2", "show", "Shows")]

    def find_by_provider_ids(self, provider_ids, kind, library_keys=None):
        return [self.found] if self.found else []

    def find_by_title(self, title, kind, library_keys=None):
        return [self.by_title] if self.by_title else []

    def get_collections(self, key):
        return list(self.collections)


@pytest.fixture
def report_parts(test_db, monkeypatch, tmp_path):
    """What a report reads: the library, TMDB, TVDB, three media servers, the renamer's folder and the drives."""
    import services.match_report as match_report
    import util.media_server.client as server_client
    from util.posters.index import build_search_index, create_new_empty_index

    placed, drive = tmp_path / "placed", tmp_path / "drive"
    for name in ("Dark (2017) {tvdb-334824}/poster.jpg", "Dark (2017) {tvdb-334824}/Season01.jpg", "Dark {tvdb-334824}/poster.jpg"):
        (placed / name).parent.mkdir(parents=True, exist_ok=True)
        (placed / name).write_bytes(b"x")
    drive.mkdir()
    files = [drive / "Dark (2017) {tvdb-334824}.jpg", drive / "Dark (2017) {tvdb-334824} - Season 1.jpg", drive / "Dark (2017) {tvdb- 111}.jpg"]
    for file in files:
        file.write_bytes(b"x")
    _store(test_db, tmdb_api_key="tmdb-key", poster_destination=str(placed), plex_instances=[
        {"name": "Plex", "url": "http://plex", "api_key": "k", "type": "plex"},
        {"name": "Jelly", "url": "http://jelly", "api_key": "k", "type": "jellyfin"},
        {"name": "Down", "url": "http://down", "api_key": "k", "type": "plex"},
    ])
    shared = {
        "type": "shows", "title": "Dark", "year": 2017, "tvdb_id": 334824, "imdb_id": "tt5753856", "monitored": True, "normalized_title": "dark",
        "alternate_titles": ["Dark (DE)"], "normalized_alternate_titles": ["darkde"], "has_episodes": True,
        "seasons": [{"season_number": 1, "season_has_episodes": True}, {"season_number": 2, "season_has_episodes": True}],
    }
    parts = {
        "records": [
            {**shared, "instance": "Sonarr", "folder": "/tv/Dark (2017)", "root_folder": "/tv", "tmdb_id_ref": 70523, "status": "ended"},
            {**shared, "instance": "Plex (Shows)", "folder": "Dark (2017)", "root_folder": None, "source": "plex"},
        ],
        "assets": [
            {"type": "shows", "title": "Dark", "year": 2017, "tvdb_id": 334824, "normalized_title": "dark", "files": [str(file) for file in files[:2]], "season_numbers": [1]},
            {"type": "shows", "title": "Dark", "year": 2017, "normalized_title": "dark", "files": [str(files[2]), str(files[0])], "season_numbers": []},
            {"type": "shows", "title": "Dark", "year": 2017, "tvdb_id": 999, "imdb_id": "tt0000001", "normalized_title": "dark", "files": ["/gone/Dark (2017) {tvdb-999}.jpg"], "season_numbers": []},
        ],
        "servers": {"Plex": _Server(found=_Found("Dark", 2017, tvdb="334824", tmdb="70523", imdb="tt5753856")), "Jelly": _Server()},
        "drive": str(drive),
    }

    def tmdb_read(path, params=None, timeout=None):
        if path.startswith("/find/"):
            return {"tv_results": [{"id": 70523}], "movie_results": []}
        return {
            "id": 70523, "name": "Dark", "original_name": "Dunkel", "first_air_date": "2017-12-01",
            "external_ids": {"imdb_id": "tt5753856", "tvdb_id": 334824}, "alternative_titles": {"results": [{"title": "Dark (DE)"}, {"title": "Dunkel"}]},
        }

    def scan(db, per_dir_callback=None):
        index = create_new_empty_index()
        for asset in parts["assets"]:
            build_search_index(index, asset["title"], asset)
        return [
            {"name": "Drive One", "style_type": "CL2K", "local_path": parts["drive"], "last_synced": "2031-05-05T06:07:08+00:00", "missing": False},
            {"name": "Never", "style_type": "MM2K", "local_path": str(tmp_path / "never"), "last_synced": None, "missing": True},
        ], index, parts["assets"], None

    def server(instance, timeout=None, raise_on_error=False):
        if instance["name"] not in parts["servers"]:
            raise ConnectionError("no answer")
        return parts["servers"][instance["name"]]

    monkeypatch.setattr(match_report, "_fetch_library_records", lambda db, item: parts["records"])
    monkeypatch.setattr(match_report.tmdb, "read", tmdb_read)
    monkeypatch.setattr(match_report, "get_tvdb_credentials", lambda db: ("tvdb-key", None))
    monkeypatch.setattr(match_report, "tvdb_get", lambda path, key, pin, params=None, what=None: {
        "name": "Dark", "year": "2017", "aliases": [{"name": "Dunkel"}],
        "remoteIds": [{"id": "tt5753856", "sourceName": "IMDB"}, {"id": "70523", "sourceName": "TheMovieDB.com"}],
    })
    monkeypatch.setattr(match_report, "_scan_source_drives", scan)
    monkeypatch.setattr(server_client, "create_media_server_client", server)
    return parts


def _kept_report(db, row, **job):
    """A report built for a row and kept on its finished job, as the report's job does."""
    from models.job import JOB_STATUS_COMPLETED, JOB_TYPE_MATCH_REPORT, create_job, update_job_state
    from services.match_report import build_match_report, render_match_report_text, report_filename
    from services.match_report_store import store_report

    report = build_match_report(db, row)
    kept = {"report": report, "report_text": render_match_report_text(report), "filename": report_filename(row)}
    done = create_job(db, job_type=JOB_TYPE_MATCH_REPORT, message="Match report ready for Dark (2017)", status=JOB_STATUS_COMPLETED, progress=100)
    store_report(db, done, kept)
    update_job_state(db, done, completed_at=datetime.now(timezone.utc), **job)
    return done, json.loads(json.dumps(kept))


def _outline(value):
    """The keys of an answer and the kind of each value, a list by its first entry."""
    if isinstance(value, dict):
        return {key: _outline(held) for key, held in value.items()}
    if isinstance(value, list):
        return [_outline(value[0])] if value else []
    return type(value).__name__


SHOW_ROW = {"media_type": "shows", "title": "Dark", "year": 2017, "tmdb_id": None, "tvdb_id": 334824, "imdb_id": None, "missing_seasons": [2], "missing_main": False, "artwork_type": None}


def test_a_match_report_under_way_answers_its_jobs_progress_and_a_failed_one_its_error(client, test_db):
    from models.job import JOB_STATUS_FAILED, JOB_STATUS_RUNNING, JOB_TYPE_MATCH_REPORT, JOB_TYPE_UNMATCHED_ASSETS, create_job, update_job_state

    waiting = create_job(test_db, job_type=JOB_TYPE_MATCH_REPORT, message="Match report queued for Dark (2017)")
    running = create_job(test_db, job_type=JOB_TYPE_MATCH_REPORT, message="Scanning drive 2/44: Solen", status=JOB_STATUS_RUNNING, progress=42)
    failed = create_job(test_db, job_type=JOB_TYPE_MATCH_REPORT, message="Building match report for Dark (2017)", status=JOB_STATUS_FAILED, progress=40)
    update_job_state(test_db, failed, error="no drives", completed_at=datetime.now(timezone.utc))
    assert _differences(client.get(f"{BASE}/unmatched-match-report/{waiting.id}").json(), {
        "job_id": waiting.id, "status": "pending", "progress": 0, "message": "Match report queued for Dark (2017)", "error": None, "result": None,
    }) == []
    assert _differences(client.get(f"{BASE}/unmatched-match-report/{running.id}").json(), {
        "job_id": running.id, "status": "running", "progress": 42, "message": "Scanning drive 2/44: Solen", "error": None, "result": None,
    }) == []
    assert _differences(client.get(f"{BASE}/unmatched-match-report/{failed.id}").json(), {
        "job_id": failed.id, "status": "failed", "progress": 40, "message": "Building match report for Dark (2017)", "error": "no drives", "result": None,
    }) == []
    # Another kind of job, or none, is no report
    other = create_job(test_db, job_type=JOB_TYPE_UNMATCHED_ASSETS, message="x")
    for missing in (other.id, 999999):
        gone = client.get(f"{BASE}/unmatched-match-report/{missing}")
        assert (gone.status_code, gone.json()) == (404, {"detail": "Match report job not found"})


SHOW_REPORT = {
    "generated_at": "str", "app_version": "str",
    "item": {
        "media_type": "str", "title": "str", "year": "int", "tmdb_id": "NoneType", "tvdb_id": "int", "imdb_id": "NoneType",
        "missing_seasons": ["int"], "missing_main": "bool", "artwork_type": "NoneType",
    },
    "library": {
        "found": "bool",
        "records": [{
            "instance": "str", "title": "str", "year": "int", "folder": "str", "folder_has_year": "bool", "tmdb_id": "int", "tvdb_id": "int",
            "imdb_id": "str", "monitored": "bool", "status": "str", "available": "bool", "source": "NoneType", "alternate_titles": ["str"],
            "seasons_with_episodes": ["int"],
        }],
        "manual_entry": "bool", "on_ignore_list": "bool", "excluded_by": [],
        "effective_ids": {"tmdb_id": "int", "tvdb_id": "int", "imdb_id": "str"}, "ids_source": "str",
    },
    "reference": {
        "tmdb": {"tmdb_id": "int", "title": "str", "tvdb_id": "int", "imdb_id": "str", "year": "int", "alternate_titles": ["str"], "alternate_titles_total": "int"},
        "tvdb": {"tvdb_id": "int", "title": "str", "year": "int", "tmdb_id": "int", "imdb_id": "str", "alternate_titles": ["str"], "alternate_titles_total": "int"},
        "plex": {
            "instance": "str", "type": "str", "title": "str", "year": "int", "library": "str", "tmdb_id": "int", "tvdb_id": "int", "imdb_id": "str",
            "servers": [{"instance": "str", "type": "str", "title": "str", "year": "int", "library": "str", "tmdb_id": "int", "tvdb_id": "int", "imdb_id": "str"}],
        },
    },
    "placed": {
        "layout": "str", "name": "str", "files": ["str"], "year": "int", "type": "str", "tmdb_id": "NoneType", "tvdb_id": "int", "imdb_id": "NoneType",
        "season_numbers": ["int"], "has_main": "bool", "matched": "bool", "reason": "str", "retrievable": "bool", "retrieved_by": "str",
        "id_conflicts": [], "siblings": ["str"],
    },
    "drives": {
        "scanned": [{"name": "str", "style_type": "str", "local_path": "str", "last_synced": "str", "missing": "bool"}],
        "total_assets": "int", "error": "NoneType",
    },
    "candidates": {
        "considered": "int", "shown": "int", "omitted": "int", "id_pool": "int",
        "items": [{
            "title": "str", "year": "int", "type": "str", "tmdb_id": "NoneType", "tvdb_id": "int", "imdb_id": "NoneType", "drive": "str",
            "files": ["str"], "season_numbers": ["int"], "has_main": "bool", "malformed_tags": [], "file_ids": "NoneType", "found_by": "str",
            "matched": "bool", "reason": "str", "newest_file": "str", "artwork_types": "NoneType",
        }],
    },
    "unscannable": [], "nonpriority_hits": [], "close_titles": [],
    "verdicts": [{"level": "str", "code": "str", "message": "str"}],
}


def test_a_finished_match_report_is_answered_as_its_job_kept_it(client, test_db, report_parts):
    done, kept = _kept_report(test_db, SHOW_ROW)
    answer = client.get(f"{BASE}/unmatched-match-report/{done.id}")
    assert answer.status_code == 200 and _differences(answer.json(), {
        "job_id": done.id, "status": "completed", "progress": 100, "message": "Match report ready for Dark (2017)", "error": None, "result": kept,
    }) == []
    report = kept["report"]
    assert sorted(kept) == ["filename", "report", "report_text"] and kept["filename"].startswith("posterflow-match-report_dark_")
    assert _differences(_outline(report), SHOW_REPORT) == []
    assert [(record["instance"], record["source"], record["status"], record["tmdb_id"]) for record in report["library"]["records"]] == [
        ("Sonarr", None, "ended", 70523), ("Plex (Shows)", "plex", None, None),
    ]
    assert _differences(report["reference"]["plex"]["servers"][1:], [
        {"instance": "Jellyfin 'Jelly'", "type": "jellyfin", "missing": True}, {"instance": "Plex 'Down'", "type": "plex", "error": "no answer"},
    ]) == []
    assert [(found["found_by"], found["matched"], found["reason"], found["drive"], found["malformed_tags"], found["file_ids"]) for found in report["candidates"]["items"]] == [
        ("id", True, "by tvdb_id", "Drive One", [], None),
        ("title", True, "by exact title", "Drive One", ["{tvdb- 111}"], {"tmdb_id": None, "tvdb_id": 334824, "imdb_id": None}),
        ("title", False, "ids mismatch", None, [], None),
    ]
    assert report["candidates"]["items"][2]["newest_file"] is None and report["drives"]["scanned"][1] == {
        "name": "Never", "style_type": "MM2K", "local_path": report["drives"]["scanned"][1]["local_path"], "last_synced": None, "missing": True,
    }


def test_a_match_report_past_its_hour_has_expired(client, test_db, report_parts):
    from models.job import JOB_STATUS_COMPLETED, JOB_TYPE_MATCH_REPORT, create_job
    from services.match_report_store import REPORT_TTL_SECONDS

    done, _ = _kept_report(test_db, SHOW_ROW)
    done.completed_at = datetime.now(timezone.utc) - timedelta(seconds=REPORT_TTL_SECONDS + 1)
    test_db.commit()
    assert _differences(client.get(f"{BASE}/unmatched-match-report/{done.id}").json(), {
        "job_id": done.id, "status": "expired", "progress": 100, "message": "Match report ready for Dark (2017)", "error": None, "result": None,
    }) == []
    # So has a finished job with no report left on it
    bare = create_job(test_db, job_type=JOB_TYPE_MATCH_REPORT, message="ready", status=JOB_STATUS_COMPLETED, progress=100)
    assert _differences(client.get(f"{BASE}/unmatched-match-report/{bare.id}").json(), {
        "job_id": bare.id, "status": "expired", "progress": 100, "message": "ready", "error": None, "result": None,
    }) == []


def test_a_report_for_a_title_found_nowhere_lists_what_the_scan_cannot_see(client, test_db, report_parts, monkeypatch, tmp_path):
    import services.match_report as match_report

    drive, other = tmp_path / "drive", tmp_path / "other"
    for file in (drive / "Rocky 2 (1979).jpg", drive / "duplicates" / "Rocky II.jpg", other / "Rocky II (1979).jpg"):
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(b"x")
    test_db.add(Drive(name="Other", drive_id="other", style_type="MM2K", subscribed=True, custom_path=str(other)))
    test_db.commit()
    report_parts.update(records=[], servers={"Plex": _Server(), "Jelly": _Server()}, assets=[
        {"type": "movies", "title": "Rocky 2", "year": 1979, "normalized_title": "rocky2", "files": [str(drive / "Rocky 2 (1979).jpg")], "season_numbers": []},
    ])
    monkeypatch.setattr(match_report.tmdb, "read", lambda path, params=None, timeout=None: {"movie_results": [], "tv_results": []})
    row = {"media_type": "movies", "title": "Rocky II", "year": 1979, "tmdb_id": None, "tvdb_id": None, "imdb_id": "tt0079817", "missing_seasons": None, "missing_main": False, "artwork_type": None}
    done, kept = _kept_report(test_db, row)
    assert _differences(client.get(f"{BASE}/unmatched-match-report/{done.id}").json()["result"], kept) == []
    report = kept["report"]
    assert _differences({part: report[part] for part in ("library", "reference", "placed", "candidates", "unscannable", "nonpriority_hits", "close_titles")}, {
        "library": {
            "found": False, "records": [], "manual_entry": False, "on_ignore_list": False, "excluded_by": [],
            "effective_ids": {"tmdb_id": None, "tvdb_id": None, "imdb_id": "tt0079817"}, "ids_source": "unmatched cache",
        },
        "reference": {
            "tmdb": {"error": "TMDB could not resolve this item from its ids"}, "tvdb": {"skipped": "TVDB check applies to series"},
            "plex": {"error": "Media server lookup failed: Plex 'Down': no answer", "servers": [
                {"instance": "Plex", "type": "plex", "missing": True}, {"instance": "Jellyfin 'Jelly'", "type": "jellyfin", "missing": True},
                {"instance": "Plex 'Down'", "type": "plex", "error": "no answer"},
            ]},
        },
        "placed": None,
        "candidates": {"considered": 1, "shown": 0, "omitted": 0, "id_pool": 0, "items": []},
        "unscannable": [{
            "file": "duplicates/Rocky II.jpg", "drive_dir": "drive",
            "reason": "it sits inside the folder 'duplicates': on this drive posters are loose files at the drive root, and subfolders are never scanned; move it to the drive root",
        }],
        "nonpriority_hits": [{"title": "Rocky II", "year": 1979, "drive": "Other", "reason": "by exact title", "files": ["Rocky II (1979).jpg"]}],
        "close_titles": [{"title": "Rocky 2", "year": 1979, "similarity": 0.77, "files": ["Rocky 2 (1979).jpg"]}],
    }) == []


def test_an_artwork_report_names_the_kinds_of_artwork_a_drive_holds_and_looks_at_no_placed_folder(client, test_db, report_parts, monkeypatch, tmp_path):
    import services.match_report as match_report
    from util.posters.index import build_search_index, create_new_empty_index

    box = {
        "type": "collections", "title": "Alien Collection", "year": None, "normalized_title": "aliencollection",
        "files": ["/art/Alien Collection/logo.png", "/art/Alien Collection/square.jpg"], "season_numbers": [],
        "slots": {"logo": "/art/Alien Collection/logo.png", "square": "/art/Alien Collection/square.jpg"},
    }

    def scan(db):
        index = create_new_empty_index()
        build_search_index(index, box["title"], box)
        return [{"name": "Art One", "style_type": "ART", "local_path": "/art", "last_synced": None, "missing": False}], index, [box], None

    monkeypatch.setattr(match_report, "_scan_artwork_drives", scan)
    monkeypatch.setattr(match_report.tmdb, "read", lambda path, params=None, timeout=None: {"id": 8091, "name": "Alien Collection"})
    _store_again(test_db, "plex_instances", [{"name": "Plex", "url": "http://plex", "api_key": "k", "type": "plex"}])
    report_parts.update(servers={"Plex": _Server(collections=[_Found("Alien Collection")])}, records=[{
        "type": "collections", "title": "Alien Collection", "year": None, "folder": "Alien Collection", "instance": "Plex (Movies)", "library_type": "movie",
        "tmdb_id_ref": 8091, "normalized_title": "aliencollection", "alternate_titles": [], "normalized_alternate_titles": [],
    }])
    row = {"media_type": "collections", "title": "Alien Collection", "year": None, "tmdb_id": 8091, "tvdb_id": None, "imdb_id": None, "missing_seasons": None, "missing_main": False, "artwork_type": "logo"}
    done, kept = _kept_report(test_db, row)
    assert _differences(client.get(f"{BASE}/unmatched-match-report/{done.id}").json()["result"], kept) == []
    report = kept["report"]
    assert kept["filename"].startswith("posterflow-match-report_alien-collection_logo_")
    assert _differences({part: report[part] for part in ("item", "library", "reference", "placed", "drives")}, {
        "item": {**row, "missing_seasons": []},
        "library": {
            "found": True, "manual_entry": False, "on_ignore_list": False, "excluded_by": [],
            "records": [{
                "instance": "Plex (Movies)", "title": "Alien Collection", "year": None, "folder": None, "folder_has_year": False, "tmdb_id": 8091,
                "tvdb_id": None, "imdb_id": None, "monitored": None, "status": None, "available": None, "source": None, "alternate_titles": [],
                "seasons_with_episodes": [],
            }],
            "effective_ids": {"tmdb_id": 8091, "tvdb_id": None, "imdb_id": None}, "ids_source": "Plex (Movies)",
        },
        "reference": {
            "tmdb": {"tmdb_id": 8091, "title": "Alien Collection", "tvdb_id": None, "imdb_id": None, "year": None, "alternate_titles": [], "alternate_titles_total": 0},
            "tvdb": {"skipped": "TVDB check applies to series"},
            "plex": {
                "instance": "Plex", "type": "plex", "title": "Alien Collection", "year": None, "library": "Movies", "tmdb_id": None, "tvdb_id": None, "imdb_id": None,
                "servers": [{"instance": "Plex", "type": "plex", "title": "Alien Collection", "year": None, "library": "Movies", "tmdb_id": None, "tvdb_id": None, "imdb_id": None}],
            },
        },
        "placed": None,
        "drives": {"scanned": [{"name": "Art One", "style_type": "ART", "local_path": "/art", "last_synced": None, "missing": False}], "total_assets": 1, "error": None},
    }) == []
    assert [(found["matched"], found["artwork_types"]) for found in report["candidates"]["items"]] == [(True, ["logo", "squareart"])]


def test_a_report_with_no_keys_and_no_servers_says_what_it_skipped(client, test_db, monkeypatch):
    import services.match_report as match_report

    monkeypatch.setattr(match_report, "_fetch_library_records", lambda db, item: [])
    monkeypatch.setattr(match_report, "get_tvdb_credentials", lambda db: (None, None))
    done, kept = _kept_report(test_db, SHOW_ROW)
    assert _differences(client.get(f"{BASE}/unmatched-match-report/{done.id}").json()["result"], kept) == []
    assert _differences({part: kept["report"][part] for part in ("reference", "placed", "drives", "candidates")}, {
        "reference": {
            "tmdb": {"skipped": "no TMDB API key configured"}, "tvdb": {"skipped": "no TVDB API key configured"},
            "plex": {"skipped": "no media server instance configured"},
        },
        "placed": None,
        "drives": {"scanned": [], "total_assets": 0, "error": "No poster drive priority configured"},
        "candidates": {"considered": 0, "shown": 0, "omitted": 0, "id_pool": 0, "items": []},
    }) == []


# ---------------------------------------------------------------- the search for a title's ids


@pytest.fixture
def tmdb_answers(test_db, monkeypatch):
    """What TMDB answers each path with; a path it has no answer for finds nothing."""
    answers = {}
    _store(test_db, tmdb_api_key="tmdb-key")
    monkeypatch.setattr("api.asset_manager.tmdb.read", lambda path, params=None, timeout=None: answers.get(path, {}))
    return answers


def _search(client, **asked):
    return client.post(f"{BASE}/unmatched-tmdb-search", json=asked)


def test_a_search_answers_each_title_found_with_its_other_ids_the_closest_first(client, tmdb_answers):
    tmdb_answers.update({
        "/search/movie": {"results": [
            {"id": 11, "title": "Heat Wave", "release_date": "1990-08-13", "poster_path": "/wave.jpg", "overview": " A hot summer. ", "popularity": 3},
            {"id": 949, "title": "Heat", "release_date": "1995-12-15", "poster_path": "/heat.jpg", "overview": "A crew of thieves.", "popularity": 50.5},
            {"id": 12, "title": "Heet", "release_date": "", "poster_path": None},
            {"id": "13", "title": "No number"},
        ]},
        "/movie/949/external_ids": {"imdb_id": "tt0113277", "tvdb_id": None},
        "/movie/11/external_ids": {"imdb_id": " ", "tvdb_id": "77"},
    })
    found = _search(client, title="Heat (1995)", year=1995, type="movie")
    assert found.status_code == 200 and _differences(found.json(), {"candidates": [
        {
            "tmdb_id": 949, "tvdb_id": None, "imdb_id": "tt0113277", "title": "Heat", "year": 1995, "poster_url": "https://image.tmdb.org/t/p/w185/heat.jpg",
            "overview": "A crew of thieves.", "popularity": 50.5, "media_type": "movie", "match_reason": "exact", "auto_matched": False,
        },
        {
            "tmdb_id": 11, "tvdb_id": 77, "imdb_id": None, "title": "Heat Wave", "year": 1990, "poster_url": "https://image.tmdb.org/t/p/w185/wave.jpg",
            "overview": "A hot summer.", "popularity": 3.0, "media_type": "movie", "match_reason": "rank_fallback", "auto_matched": False,
        },
        {
            "tmdb_id": 12, "tvdb_id": None, "imdb_id": None, "title": "Heet", "year": None, "poster_url": None,
            "overview": "", "popularity": 0.0, "media_type": "movie", "match_reason": "rank_fallback", "auto_matched": False,
        },
    ]}) == []
    tmdb_answers.clear()
    assert _differences(_search(client, title="Nothing like it", type="movie").json(), {"candidates": []}) == []


def test_a_search_puts_the_title_its_id_names_first_and_lists_it_once(client, tmdb_answers):
    tmdb_answers.update({
        "/search/tv": {"results": [
            {"id": 1396, "name": "Breaking Bad", "first_air_date": "2008-01-20", "poster_path": "/bb.jpg", "overview": "Chemistry.", "popularity": 80.0},
            {"id": 70523, "name": "Dark", "first_air_date": "2017-12-01", "poster_path": "/dark.jpg", "overview": "Time.", "popularity": 60},
        ]},
        "/tv/70523": {"id": 70523, "name": "Dark", "first_air_date": "2017-12-01", "poster_path": "/dark.jpg", "overview": "Time.", "popularity": 60},
        "/tv/70523/external_ids": {"imdb_id": "tt5753856", "tvdb_id": 334824},
    })
    found = _search(client, title="Dunkel", year=None, type="show", tmdb_id=70523, tvdb_id=5, imdb_id="tt9")
    dark = {
        "tmdb_id": 70523, "tvdb_id": 334824, "imdb_id": "tt5753856", "title": "Dark", "year": 2017, "poster_url": "https://image.tmdb.org/t/p/w185/dark.jpg",
        "overview": "Time.", "popularity": 60.0, "media_type": "show", "match_reason": "id_exact", "auto_matched": True,
    }
    assert found.status_code == 200 and _differences(found.json(), {"candidates": [dark, {
        "tmdb_id": 1396, "tvdb_id": None, "imdb_id": None, "title": "Breaking Bad", "year": 2008, "poster_url": "https://image.tmdb.org/t/p/w185/bb.jpg",
        "overview": "Chemistry.", "popularity": 80.0, "media_type": "show", "match_reason": "rank_fallback", "auto_matched": False,
    }]}) == []
    # Found by another id, as the other kind: listed as that kind, with the ids asked with where TMDB has none
    tmdb_answers.clear()
    tmdb_answers["/find/tt0113277"] = {"movie_results": [{"id": 949, "title": "Heat", "release_date": "1995-12-15"}], "tv_results": []}
    assert _differences(_search(client, title="Heat", type="show", tvdb_id=5, imdb_id="tt0113277").json(), {"candidates": [{
        "tmdb_id": 949, "tvdb_id": None, "imdb_id": "tt0113277", "title": "Heat", "year": 1995, "poster_url": None,
        "overview": "", "popularity": 0.0, "media_type": "movie", "match_reason": "id_exact", "auto_matched": True,
    }]}) == []


def test_a_search_for_a_person_or_a_collection_answers_what_tmdb_keeps_for_one(client, tmdb_answers):
    tmdb_answers.update({
        "/search/person": {"results": [
            {"id": 3084, "name": "Marlon Brando", "profile_path": "/brando.jpg", "known_for_department": "Acting", "popularity": 12.5},
            {"id": 5, "name": " ", "profile_path": "/x.jpg"}, {"id": 6, "name": "No Picture"},
        ]},
        "/search/collection": {"results": [{"id": 8091, "name": "Alien Collection", "poster_path": "/alien.jpg", "overview": "Xenomorphs."}]},
    })
    assert _differences(_search(client, title="Brando", type="person").json(), {"candidates": [
        {
            "tmdb_id": 3084, "tvdb_id": None, "imdb_id": None, "title": "Marlon Brando", "year": None, "poster_url": "https://image.tmdb.org/t/p/w185/brando.jpg",
            "overview": "Acting", "popularity": 12.5, "media_type": "person", "match_reason": "person_result",
        },
        {
            "tmdb_id": 6, "tvdb_id": None, "imdb_id": None, "title": "No Picture", "year": None, "poster_url": None,
            "overview": "", "popularity": 0.0, "media_type": "person", "match_reason": "person_result",
        },
    ]}) == []
    assert _differences(_search(client, title="Alien Collection", type="collection").json(), {"candidates": [{
        "tmdb_id": 8091, "tvdb_id": None, "imdb_id": None, "title": "Alien Collection", "year": None, "poster_url": "https://image.tmdb.org/t/p/w185/alien.jpg",
        "overview": "Xenomorphs.", "popularity": 0.0, "media_type": "collection", "match_reason": "exact_title", "auto_matched": False,
    }]}) == []


def test_a_search_for_a_show_tmdb_does_not_know_answers_tvdbs_shows(client, test_db, tmdb_answers, monkeypatch):
    _store(test_db, tvdb_api_key="tvdb-key")
    monkeypatch.setattr("services.tvdb.get_tvdb_credentials", lambda db: ("tvdb-key", None))
    monkeypatch.setattr("services.tvdb.fetch_series", lambda tvdb_id, api_key, pin: {
        "id": 361753, "name": "Foute Vrienden", "year": "2015", "image": "/banners/posters/361753-1.jpg", "remoteIds": [{"id": "tt4567890", "sourceName": "IMDB"}],
    })
    monkeypatch.setattr("services.tvdb.search_series", lambda title, year, api_key, pin: [
        {"tvdb_id": "361753", "name": "Foute Vrienden", "first_air_time": "2015-03-01", "image_url": "https://artworks.thetvdb.com/a.jpg", "overview": " Pranks. "},
        {"id": 7, "name": "Foute Mannen"}, {"id": 8, "name": ""},
    ])
    tmdb_answers["/search/tv"] = {"results": [{"id": 900, "name": "Fout", "first_air_date": "2001-01-01"}]}
    loose = {
        "tmdb_id": 900, "tvdb_id": None, "imdb_id": None, "title": "Fout", "year": 2001, "poster_url": None,
        "overview": "", "popularity": 0.0, "media_type": "show", "match_reason": "rank_fallback", "auto_matched": False,
    }
    by_id = {
        "tmdb_id": None, "tvdb_id": 361753, "imdb_id": "tt4567890", "title": "Foute Vrienden", "year": 2015,
        "poster_url": "https://artworks.thetvdb.com/banners/posters/361753-1.jpg", "overview": "", "popularity": 0.0, "media_type": "show",
        "match_reason": "tvdb_id_exact", "auto_matched": True, "source": "tvdb",
    }
    assert _differences(_search(client, title="Foute Vrienden", year=2015, type="show", tvdb_id=361753, tvdb_fallback=True).json(), {"candidates": [by_id, loose]}) == []
    searched = _search(client, title="Foute Vrienden", year=2015, type="show", tvdb_fallback=True)
    assert searched.status_code == 200 and _differences(searched.json(), {"candidates": [
        {**by_id, "imdb_id": None, "poster_url": "https://artworks.thetvdb.com/a.jpg", "overview": "Pranks.", "match_reason": "exact", "auto_matched": False},
        loose,
        {
            "tmdb_id": None, "tvdb_id": 7, "imdb_id": None, "title": "Foute Mannen", "year": None, "poster_url": None, "overview": "", "popularity": 0.0,
            "media_type": "show", "match_reason": "rank_fallback", "auto_matched": False, "source": "tvdb",
        },
    ]}) == []
    # Without the page asking for them, TVDB's shows are left out
    assert _differences(_search(client, title="Foute Vrienden", year=2015, type="show").json(), {"candidates": [loose]}) == []


def test_a_search_that_cannot_be_made_says_why(client, test_db, monkeypatch):
    from services import tmdb

    no_key = _search(client, title="Heat", type="movie")
    assert (no_key.status_code, no_key.json()) == (400, {"detail": "TMDB API key is not configured. Add it in Settings → General → API Keys."})
    _store(test_db, tmdb_api_key="tmdb-key")
    assert (_search(client, title="  ", type="movie").status_code, _search(client, title="  ", type="movie").json()) == (400, {"detail": "title is required"})
    assert _search(client, title="Heat", type="series").json() == {"detail": "type must be one of: movie, show, collection, person"}
    assert _search(client, type="movie").status_code == 422

    def fails(path, params=None, timeout=None):
        raise tmdb.TmdbError("down", status=503)

    monkeypatch.setattr("api.asset_manager.tmdb.read", fails)
    failed = _search(client, title="Heat", type="movie")
    assert (failed.status_code, failed.json()) == (502, {"detail": "The TMDB search failed (status 503). Try again."})


# ---------------------------------------------------------------- manual media


def _entry(row, **said):
    return {"id": row.id, "title": row.title, "year": row.year, "media_type": row.media_type, "tmdb_id": row.tmdb_id, "tvdb_id": row.tvdb_id,
            "imdb_id": row.imdb_id, "seasons": [], "created_at": row.created_at.isoformat(), **said}


def test_a_fresh_install_has_no_manual_media(client):
    listed = client.get(f"{BASE}/manual-media")
    assert (listed.status_code, listed.json()) == (200, {"entries": []})


def test_manual_media_is_listed_oldest_first_with_the_seasons_each_show_was_given(client, test_db):
    made = datetime(2026, 8, 5, 12, tzinfo=timezone.utc)
    show = ManualMediaEntry(title="Dark", year=2017, media_type="show", tvdb_id=334824, seasons_json="[0, 1, 2]", created_at=made + timedelta(hours=1))
    movie = ManualMediaEntry(title="Heat", year=1995, media_type="movie", tmdb_id=949, imdb_id="tt0113277", created_at=made)
    unreadable = ManualMediaEntry(title="Lost", media_type="show", seasons_json="not json", created_at=made + timedelta(hours=2))
    test_db.add_all([show, movie, unreadable])
    test_db.commit()

    listed = client.get(f"{BASE}/manual-media")
    assert listed.status_code == 200 and _differences(listed.json(), {"entries": [
        {"id": movie.id, "title": "Heat", "year": 1995, "media_type": "movie", "tmdb_id": 949, "tvdb_id": None, "imdb_id": "tt0113277",
         "seasons": [], "created_at": "2026-08-05T12:00:00+00:00"},
        {"id": show.id, "title": "Dark", "year": 2017, "media_type": "show", "tmdb_id": None, "tvdb_id": 334824, "imdb_id": None,
         "seasons": [0, 1, 2], "created_at": "2026-08-05T13:00:00+00:00"},
        {"id": unreadable.id, "title": "Lost", "year": None, "media_type": "show", "tmdb_id": None, "tvdb_id": None, "imdb_id": None,
         "seasons": [], "created_at": "2026-08-05T14:00:00+00:00"},
    ]}) == []


def test_adding_manual_media_answers_the_entry_it_saved(client, test_db):
    sent = [
        ({"title": "  Heat ", "year": 1995, "media_type": " Movie", "seasons_count": 3, "include_specials": True, "tmdb_id": 949, "imdb_id": "tt0113277"}, []),
        ({"title": "Dark", "year": 2017, "media_type": "show", "seasons_count": 3, "include_specials": True, "tvdb_id": 334824}, [0, 1, 2, 3]),
        ({"title": "Lost", "media_type": "show", "seasons_count": 2}, [1, 2]),
        ({"title": "Extras", "media_type": "show", "include_specials": True}, [0]),
        ({"title": "Bare", "media_type": "show", "seasons_count": 0}, []),
    ]
    for body, seasons in sent:
        added = client.post(f"{BASE}/manual-media", json=body)
        test_db.expire_all()
        row = test_db.query(ManualMediaEntry).order_by(ManualMediaEntry.id.desc()).first()
        assert added.status_code == 200 and _differences(added.json(), {"success": True, "entry": _entry(row, seasons=seasons)}) == []
        assert row.created_at.isoformat().endswith("+00:00")
    assert [(row.title, row.media_type, row.seasons_json) for row in test_db.query(ManualMediaEntry).order_by(ManualMediaEntry.id)] == [
        ("Heat", "movie", None), ("Dark", "show", "[0, 1, 2, 3]"), ("Lost", "show", "[1, 2]"), ("Extras", "show", "[0]"), ("Bare", "show", None),
    ]


def test_manual_media_without_a_title_or_of_no_known_kind_is_refused(client, test_db):
    for body, refusal in (
        ({"title": "   ", "media_type": "movie"}, "title is required"),
        ({"title": "Heat", "media_type": "film"}, "media_type must be 'movie' or 'show'"),
        ({"title": "Alien Collection", "media_type": "collection"}, "media_type must be 'movie' or 'show'"),
    ):
        refused = client.post(f"{BASE}/manual-media", json=body)
        assert (refused.status_code, refused.json()) == (400, {"detail": refusal})
    assert client.post(f"{BASE}/manual-media", json={"title": "Heat"}).status_code == 422
    assert client.post(f"{BASE}/manual-media", json={"media_type": "movie"}).status_code == 422
    assert test_db.query(ManualMediaEntry).count() == 0


def test_removing_manual_media_answers_the_id_it_removed(client, test_db):
    kept = ManualMediaEntry(title="Heat", year=1995, media_type="movie")
    gone = ManualMediaEntry(title="Dark", year=2017, media_type="show", seasons_json="[1]")
    test_db.add_all([kept, gone])
    test_db.commit()
    gone_id = gone.id

    removed = client.delete(f"{BASE}/manual-media/{gone_id}")
    assert removed.status_code == 200 and _differences(removed.json(), {"success": True, "deleted_id": gone_id}) == []
    again = client.delete(f"{BASE}/manual-media/{gone_id}")
    assert (again.status_code, again.json()) == (404, {"detail": "Entry not found"})
    test_db.expire_all()
    assert [row.title for row in test_db.query(ManualMediaEntry)] == ["Heat"]


# ---------------------------------------------------------------- workflows


# A new workflow's steps
EVERY_STEP = {
    "idarr": {"enabled": False, "stop_on_error": False, "scope_indices": [], "sync_after_run": False},
    "sync_drives": {"enabled": True, "stop_on_error": True, "posters": True, "artwork": False},
    "rename_assets": {"enabled": True, "stop_on_error": True},
    "detect_unmatched": {"enabled": True, "stop_on_error": True},
    "border_replacer": {"enabled": False, "stop_on_error": True},
    "asset_upload": {"enabled": False, "stop_on_error": False},
    "cleanup_assets": {"enabled": True, "delete_unknown": False},
}


# The steps of a saved workflow that names none: a run skips each, so each is off
NO_STEP = {step: {**values, "enabled": False} for step, values in EVERY_STEP.items()}


def _steps(**said):
    return {**copy.deepcopy(EVERY_STEP), **said}


def _workflow(db, name, config, default=False):
    row = Workflow(name=name, config=config if isinstance(config, str) else json.dumps(config), is_default=default)
    db.add(row)
    db.commit()
    return row


def test_a_fresh_install_lists_no_workflows(client):
    listed = client.get(f"{BASE}/workflows")
    assert (listed.status_code, listed.json()) == (200, [])


def test_workflows_are_listed_in_the_order_made_with_every_step_filled_in(client, test_db):
    whole = _steps(
        idarr={"enabled": True, "stop_on_error": True, "scope_indices": [0, 2], "sync_after_run": True},
        sync_drives={"enabled": False, "stop_on_error": False, "posters": False, "artwork": True},
        asset_upload={"enabled": True, "stop_on_error": True},
        cleanup_assets={"enabled": False, "delete_unknown": True},
    )
    rows = [
        _workflow(test_db, "Whole", whole, default=True),
        _workflow(test_db, "No step named", {}),
        _workflow(test_db, "Unreadable", "not json"),
        _workflow(test_db, "A list", [1, 2]),
        # Saved before the cleanup and IDarr steps existed
        _workflow(test_db, "Before cleanup", {step: values for step, values in EVERY_STEP.items() if step not in ("cleanup_assets", "idarr")}),
        # As earlier versions kept them: the rename as two steps, detection with a pick per kind, steps with keys missing
        _workflow(test_db, "Earlier", {
            "rename_posters": {"enabled": False, "stop_on_error": False}, "rename_artwork": {"enabled": True},
            "detect_unmatched": {"enabled": False, "stop_on_error": False, "posters": True, "artwork": True},
            "sync_drives": {"enabled": True, "stop_on_error": True},
            "cleanup_assets": {"delete_unknown": 1},
            "idarr": {"enabled": 1, "scope_indices": [1, "2", None, 3]},
            "border_replacer": "on", "overlays": {"enabled": True, "stop_on_error": True},
        }),
    ]

    listed = client.get(f"{BASE}/workflows")
    assert listed.status_code == 200 and _differences(listed.json(), [
        {"id": rows[0].id, "name": "Whole", "is_default": True, "config": whole},
        {"id": rows[1].id, "name": "No step named", "is_default": False, "config": NO_STEP},
        # What cannot be read runs as a new workflow would
        {"id": rows[2].id, "name": "Unreadable", "is_default": False, "config": EVERY_STEP},
        {"id": rows[3].id, "name": "A list", "is_default": False, "config": EVERY_STEP},
        {"id": rows[4].id, "name": "Before cleanup", "is_default": False, "config": _steps(cleanup_assets={"enabled": False, "delete_unknown": False})},
        {"id": rows[5].id, "name": "Earlier", "is_default": False, "config": _steps(
            rename_assets={"enabled": True, "stop_on_error": False},
            detect_unmatched={"enabled": False, "stop_on_error": False},
            cleanup_assets={"enabled": False, "delete_unknown": True},
            idarr={"enabled": True, "stop_on_error": False, "scope_indices": [1, 3], "sync_after_run": False},
        )},
    ]) == []


def test_a_new_workflow_answers_itself_and_the_first_one_is_the_default(client, test_db):
    first = client.post(f"{BASE}/workflows", json={"name": "  Nightly "})
    second = client.post(f"{BASE}/workflows", json={"name": "Sync only", "config": {
        "rename_assets": {"enabled": False}, "detect_unmatched": {"enabled": False, "stop_on_error": False}, "cleanup_assets": {"enabled": False},
        "sync_drives": {"artwork": True}, "idarr": {"enabled": True, "scope_indices": [1]},
    }})
    rows = test_db.query(Workflow).order_by(Workflow.id).all()
    assert first.status_code == 200 and _differences(first.json(), {"id": rows[0].id, "name": "Nightly", "is_default": True, "config": EVERY_STEP}) == []
    assert second.status_code == 200 and _differences(second.json(), {"id": rows[1].id, "name": "Sync only", "is_default": False, "config": _steps(
        rename_assets={"enabled": False, "stop_on_error": True}, detect_unmatched={"enabled": False, "stop_on_error": False},
        cleanup_assets={"enabled": False, "delete_unknown": False}, sync_drives={"enabled": True, "stop_on_error": True, "posters": True, "artwork": True},
        idarr={"enabled": True, "stop_on_error": False, "scope_indices": [1], "sync_after_run": False},
    )}) == []
    # What is kept is every step as the request model fills it in
    assert json.loads(rows[1].config) == second.json()["config"]

    refused = client.post(f"{BASE}/workflows", json={"name": "   "})
    assert (refused.status_code, refused.json()) == (400, {"detail": "Workflow name is required"})
    assert client.post(f"{BASE}/workflows", json={}).status_code == 422
    assert client.post(f"{BASE}/workflows", json={"name": "Bad", "config": {"sync_drives": {"enabled": "maybe"}}}).status_code == 422
    assert test_db.query(Workflow).count() == 2


def test_saving_a_workflow_answers_it_as_saved_and_only_one_is_the_default(client, test_db):
    first = _workflow(test_db, "Nightly", EVERY_STEP, default=True)
    second = _workflow(test_db, "Weekly", EVERY_STEP)

    renamed = client.put(f"{BASE}/workflows/{second.id}", json={"name": " Weekend ", "config": {"border_replacer": {"enabled": True, "stop_on_error": False}}})
    changed = _steps(border_replacer={"enabled": True, "stop_on_error": False})
    assert renamed.status_code == 200 and _differences(renamed.json(), {"id": second.id, "name": "Weekend", "is_default": False, "config": changed}) == []

    promoted = client.put(f"{BASE}/workflows/{second.id}", json={"is_default": True})
    assert promoted.status_code == 200 and _differences(promoted.json(), {"id": second.id, "name": "Weekend", "is_default": True, "config": changed}) == []
    # Saying it is not the default changes nothing: another one has to be made the default
    unchanged = client.put(f"{BASE}/workflows/{second.id}", json={"is_default": False})
    assert unchanged.status_code == 200 and unchanged.json()["is_default"] is True
    test_db.expire_all()
    assert [(row.name, row.is_default) for row in test_db.query(Workflow).order_by(Workflow.id)] == [("Nightly", False), ("Weekend", True)]

    blank = client.put(f"{BASE}/workflows/{first.id}", json={"name": "  "})
    assert (blank.status_code, blank.json()) == (400, {"detail": "Workflow name cannot be empty"})
    missing = client.put(f"{BASE}/workflows/9999", json={"name": "Gone"})
    assert (missing.status_code, missing.json()) == (404, {"detail": "Workflow not found"})


def test_deleting_a_workflow_passes_the_default_on_and_the_last_one_stays(client, test_db):
    first = _workflow(test_db, "Nightly", EVERY_STEP, default=True)
    second = _workflow(test_db, "Weekly", EVERY_STEP)
    first_id, second_id = first.id, second.id

    deleted = client.delete(f"{BASE}/workflows/{first_id}")
    assert deleted.status_code == 200 and _differences(deleted.json(), {"success": True}) == []
    test_db.expire_all()
    assert [(row.name, row.is_default) for row in test_db.query(Workflow)] == [("Weekly", True)]

    last = client.delete(f"{BASE}/workflows/{second_id}")
    assert (last.status_code, last.json()) == (400, {"detail": "Cannot delete the only workflow"})
    missing = client.delete(f"{BASE}/workflows/{first_id}")
    assert (missing.status_code, missing.json()) == (404, {"detail": "Workflow not found"})


# ---------------------------------------------------------------- the workflow run


@pytest.fixture
def runs(monkeypatch):
    """The workflow runs handed to the job queue, as (job id, dry run, the steps it was given)."""
    queued = []
    monkeypatch.setattr("api.asset_manager.job_queue.submit", lambda run, job_id, _job_id, dry_run, **more: queued.append((job_id, dry_run, more["config_override"])))
    return queued


def test_running_a_workflow_answers_the_job_it_queued(client, test_db, runs):
    _workflow(test_db, "Nightly", EVERY_STEP, default=True)
    picked = _workflow(test_db, "Sync only", {"sync_drives": {"enabled": True, "stop_on_error": False}})

    started = client.post(f"{BASE}/flow/run", json={"dry_run": True, "workflow_id": picked.id})
    job = test_db.query(Job).one()
    assert started.status_code == 200 and _differences(started.json(), {
        "success": True, "job_id": job.id, "status": "pending", "message": "Workflow queued in background. Monitor progress via job status.",
    }) == []
    assert (job.job_type, job.message, job.status) == ("workflow", "Workflow pending (dry run)...", "pending")
    # The run is given the steps the list shows for that workflow
    assert runs == [(job.id, True, {**NO_STEP, "sync_drives": {"enabled": True, "stop_on_error": False, "posters": True, "artwork": False}})]
    assert client.get(f"{BASE}/workflows").json()[1]["config"] == runs[0][2]

    again = client.post(f"{BASE}/flow/run", json={})
    assert (again.status_code, again.json()) == (409, {"detail": "Workflow is already running. Please wait for it to complete before starting another."})
    assert test_db.query(Job).count() == 1


def test_a_run_that_names_no_workflow_runs_the_default_one(client, test_db, runs, monkeypatch):
    _workflow(test_db, "Weekly", {"rename_assets": {"enabled": False, "stop_on_error": True}})
    _workflow(test_db, "Nightly", EVERY_STEP, default=True)

    for body in (None, {}, {"workflow_id": 9999}):
        monkeypatch.setattr("api.asset_manager._flow_job", None)
        started = client.post(f"{BASE}/flow/run") if body is None else client.post(f"{BASE}/flow/run", json=body)
        assert started.status_code == 200 and started.json()["status"] == "pending"
    assert [(dry_run, steps) for _, dry_run, steps in runs] == [(False, EVERY_STEP)] * 3
    assert [job.message for job in test_db.query(Job)] == ["Workflow pending..."] * 3
    assert client.post(f"{BASE}/flow/run", json={"dry_run": "maybe"}).status_code == 422


def test_uploading_a_border_overlay_answers_with_its_name_as_the_users_own(client, tmp_path, monkeypatch):
    from test_asset_manager_api import _overlay_png_bytes

    monkeypatch.setattr("api.asset_manager.USER_OVERLAY_DIR", tmp_path / "frames")

    uploaded = client.post(f"{BASE}/border-replacer/overlays/upload", files={"file": ("my frame.png", _overlay_png_bytes("RGBA"), "image/png")})

    assert uploaded.json() == {"success": True, "name": "my frame.png", "source": "user"}
    assert (tmp_path / "frames" / "my frame.png").is_file()
