"""What the Asset Upload routes answer with, whole."""
import json
import time
from datetime import datetime, timezone

import pytest

from api.asset_upload import even_shares
from core.auth import set_password
from models.asset_upload import AssetUploadRecord
from models.drive import Drive
from models.job import Job
from models.setting import Setting
from test_overlays_answers import _differences
from util.media_server.types import MediaServerItem

BASE = "/api/posterflow/asset-upload"
_FRESH_WEBHOOK = {
    "enabled": True, "remove_overlay_label": True, "artwork": False, "cards": False, "rename_then_upload": True,
    "adopt_existing_processed": True, "retry_attempts": 10, "retry_delay_seconds": 30, "upload_delay_ms": 50,
}
_FRESH_MANUAL = {
    "dry_run": True, "reapply": False, "remove_overlay_label": False, "sync_before_upload": False, "rename_before_upload": True,
    "border_before_upload": False, "upload_delay_ms": 50, "upload_artwork": False, "upload_cards": False,
}


def _store(db, **settings):
    db.add_all([Setting(key=key, value=value if isinstance(value, str) else json.dumps(value)) for key, value in settings.items()])
    db.commit()


@pytest.fixture
def submitted(monkeypatch):
    """What the routes hand to the job queue, as (function name, arguments after the two job ids)."""
    calls = []
    monkeypatch.setattr("api.asset_upload.job_queue.submit", lambda run, *args, **_: calls.append((run.__name__, args[2:])))
    return calls


def _source_drive(db):
    db.add(Drive(id=1, name="MM2K Movies", drive_id="drive-1", style_type="MM2K", subscribed=True))
    _store(db, poster_drive_priority={"drive_ids": [1]})


# ---------------------------------------------------------------- starting an upload


def test_starting_an_upload_answers_the_job_it_queued(client, test_db, submitted):
    started = client.post(f"{BASE}/run")
    job = test_db.query(Job).one()
    assert started.status_code == 200 and _differences(started.json(), {
        "success": True, "job_id": job.id, "status": "pending",
        "message": "Asset upload queued in background. Monitor progress via job status.",
    }) == []
    assert (job.job_type, job.message) == ("asset_upload", "Starting asset upload...")
    assert submitted == [("run_asset_upload_background_job", (False, False, False))]


def test_an_upload_with_steps_before_it_queues_those_first_and_answers_the_uploads_own_job(client, test_db, submitted):
    started = client.post(f"{BASE}/run", json={"dry_run": True, "reapply": True, "remove_overlay_label": True, "rename_before_upload": True})
    before, upload = test_db.query(Job).order_by(Job.id).all()
    assert _differences(started.json(), {
        "success": True, "job_id": upload.id, "status": "pending",
        "message": "Asset upload queued in background. Monitor progress via job status.",
    }) == []
    assert (before.job_type, upload.job_type, upload.message) == ("workflow", "asset_upload", "Starting asset upload (reapply) (dry run)...")
    assert [name for name, _ in submitted] == ["run_flow_background_job", "run_asset_upload_background_job"]
    assert submitted[1][1] == (True, True, True)


def test_starting_a_single_upload_answers_the_job_it_queued(client, test_db, submitted):
    _source_drive(test_db)
    movie = client.post(f"{BASE}/run-single", json={"media_type": " Movie ", "title": " The Matrix ", "year": 1999, "imdb_id": " TT0133093 "})
    job = test_db.query(Job).one()
    assert movie.status_code == 200 and _differences(movie.json(), {
        "success": True, "job_id": job.id, "status": "pending", "message": "Manual single upload queued for movie: The Matrix.",
    }) == []
    assert (job.job_type, job.message) == ("asset_upload_single", "Queued manual single upload for movie: The Matrix")
    assert submitted[0][1] == ({
        "media_type": "movie", "title": "The Matrix", "year": 1999, "season_number": None, "tmdb_id": None, "tvdb_id": None,
        "imdb_id": "tt0133093", "plex_rating_key": None, "dry_run": False, "reapply": False, "remove_overlay_label": False,
        "rename_before_upload": True,
    },)

    season = client.post(f"{BASE}/run-single", json={"media_type": "show", "title": "Dark", "season_number": 2})
    assert season.json()["message"] == "Manual single upload queued for show: Dark (Season 2)."


def test_a_single_upload_refuses_what_it_cannot_start(client, test_db, submitted):
    def refused(**body):
        answer = client.post(f"{BASE}/run-single", json=body)
        return answer.status_code, answer.json()

    assert refused(media_type="episode", title="Pilot") == (400, {"detail": "media_type must be 'movie', 'show', or 'collection'."})
    assert refused(media_type="movie", title="  ") == (400, {"detail": "title is required."})
    assert refused(media_type="movie", title="Heat") == (400, {"detail": "No drive priority configured. Configure in Asset Manager → Drive Priority tab."})
    assert client.post(f"{BASE}/run-single", json={"title": "Heat"}).status_code == 422
    assert client.post(f"{BASE}/run-single", json={"media_type": "movie"}).status_code == 422
    assert submitted == [] and test_db.query(Job).count() == 0


# ---------------------------------------------------------------- searching the media servers


class _Server:
    """A media server that finds what it was given."""

    def __init__(self, found=(), error=None):
        self.found, self.error, self.asked = list(found), error, []

    def search(self, query, media_types=None, limit=30):
        self.asked.append((query, media_types, limit))
        if self.error:
            raise self.error
        return list(self.found)[:limit]


def _servers(monkeypatch, db, **by_name):
    """Media servers by name; None is one that cannot be reached."""
    _store(db, plex_instances=[{"name": name, "url": "http://server", "api_key": "key"} for name in by_name])
    monkeypatch.setattr("util.media_server.client.create_media_server_client", lambda instance: by_name[instance["name"]])


def _search(client, **query):
    return client.get(f"{BASE}/plex-search", params=query).json()


def test_a_search_with_nothing_to_look_for_or_nowhere_to_look(client, test_db):
    assert _differences(_search(client, q="  "), {"query": "", "count": 0, "items": []}) == []
    assert _differences(_search(client, q=" heat "), {"query": "heat", "count": 0, "items": [], "error": "No media server instances configured."}) == []
    _store(test_db, plex_instances="not json")
    assert _differences(_search(client, q="heat"), {"query": "heat", "count": 0, "items": [], "error": "Invalid media server instances configuration."}) == []
    assert client.get(f"{BASE}/plex-search").status_code == 422


def test_a_search_lists_what_each_server_found_with_its_ids_and_picture(client, test_db, monkeypatch):
    plex = _Server([
        MediaServerItem(
            item_id="101", item_type="Movie", title="Heat", year=1995, provider_ids={"tmdb": "949", "tvdb": "none", "imdb": "tt0113277"},
            library_name="Movies", thumb_path="/library/metadata/101/thumb/1",
        ),
        MediaServerItem(item_id="101", item_type="movie", title="Heat again"),
        MediaServerItem(item_id="", item_type="collection", title=None),
        MediaServerItem(item_id="", item_type="collection", title="A second one with no id"),
    ])
    jellyfin = _Server([MediaServerItem(item_id="abc", item_type="show", title="Dark", year=2017, provider_ids={"tvdb": "334824"}, library_name="Shows")])
    _servers(monkeypatch, test_db, Plex=plex, **{"Jelly fin": jellyfin})

    assert _differences(_search(client, q=" heat ", limit=500), {"query": "heat", "count": 3, "items": [
        {
            "media_type": "movie", "title": "Heat", "year": 1995, "tmdb_id": 949, "tvdb_id": None, "imdb_id": "tt0113277",
            "plex_rating_key": "101", "plex_instance": "Plex", "library_name": "Movies",
            "thumb_url": "/api/posterflow/asset-upload/plex-thumb?instance=Plex&key=%2Flibrary%2Fmetadata%2F101%2Fthumb%2F1",
        },
        {
            "media_type": "collection", "title": "", "year": None, "tmdb_id": None, "tvdb_id": None, "imdb_id": None,
            "plex_rating_key": None, "plex_instance": "Plex", "library_name": "", "thumb_url": None,
        },
        {
            "media_type": "show", "title": "Dark", "year": 2017, "tmdb_id": None, "tvdb_id": 334824, "imdb_id": None,
            "plex_rating_key": "abc", "plex_instance": "Jelly fin", "library_name": "Shows", "thumb_url": None,
        },
    ]}) == []
    # Every kind of title is looked for, and no more than a hundred of them
    assert plex.asked == jellyfin.asked == [("heat", ["movie", "show", "collection"], 100)]


def test_a_search_keeps_to_one_kind_and_skips_a_server_it_cannot_ask(client, test_db, monkeypatch):
    found = _Server([MediaServerItem(item_id=str(number), item_type="show", title=f"Dark {number}") for number in range(3)])
    _servers(monkeypatch, test_db, Gone=None, Broken=_Server(error=RuntimeError("down")), First=found, Second=found)
    test_db.query(Setting).filter(Setting.key == "plex_instances").one().value = json.dumps([
        "not a server", {"name": "No address", "api_key": "key"},
        *({"name": name, "url": "http://server", "api_key": "key"} for name in ("Gone", "Broken", "First", "Second")),
    ])
    test_db.commit()

    answer = _search(client, q="dark", media_type=" Show ", limit=2)
    assert [(item["plex_instance"], item["title"]) for item in answer["items"]] == [("First", "Dark 0"), ("Second", "Dark 0")]
    assert answer["count"] == 2 and found.asked == [("dark", ["show"], 2), ("dark", ["show"], 2)]
    assert _search(client, q="dark", limit=0)["count"] == 1


def _titles(count):
    return _Server([MediaServerItem(item_id=str(number), item_type="movie", title=f"Title {number}") for number in range(count)])


def test_a_searchs_limit_is_shared_evenly_between_the_servers(client, test_db, monkeypatch):
    def shared(limit=25, **by_name):
        test_db.query(Setting).filter(Setting.key == "plex_instances").delete()
        _servers(monkeypatch, test_db, **by_name)
        answer = _search(client, q="the", limit=limit)
        assert answer["count"] == len(answer["items"])
        return [(item["plex_instance"], item["title"]) for item in answer["items"]]

    def each(listed, *names):
        return [sum(1 for name, _ in listed if name == wanted) for wanted in names]

    assert each(shared(Plex=_titles(40), Jellyfin=_titles(40), Tofa=_titles(40)), "Plex", "Jellyfin", "Tofa") == [9, 8, 8]
    assert each(shared(Plex=_titles(40), Tofa=_titles(40)), "Plex", "Tofa") == [13, 12]
    assert each(shared(Plex=_titles(40)), "Plex") == [25]
    # What one server leaves unused goes to those with more, and a search that fits is listed whole
    assert each(shared(Plex=_titles(40), Jellyfin=_titles(1), Tofa=_titles(3)), "Plex", "Jellyfin", "Tofa") == [21, 1, 3]
    assert each(shared(Plex=_titles(4), Jellyfin=_titles(4), Tofa=_titles(5)), "Plex", "Jellyfin", "Tofa") == [4, 4, 5]
    # Each server's titles stay together, its first ones kept
    assert shared(limit=4, Plex=_titles(3), Tofa=_titles(3)) == [("Plex", "Title 0"), ("Plex", "Title 1"), ("Tofa", "Title 0"), ("Tofa", "Title 1")]


def test_even_shares_of_a_limit():
    assert even_shares([], 25) == []
    assert even_shares([0, 0], 25) == [0, 0]
    assert even_shares([30, 30, 30], 25) == [9, 8, 8]
    assert even_shares([30, 2, 30], 25) == [12, 2, 11]
    # Fewer places than servers: the first servers get them
    assert even_shares([5, 5, 5, 5], 2) == [1, 1, 0, 0]


# ---------------------------------------------------------------- the webhook token


def test_the_webhook_token_is_made_on_first_read_and_replaced_on_request(client, test_db):
    first = client.get(f"{BASE}/webhook-token").json()
    token = first["token"]
    assert len(token) >= 32 and _differences(first, {"token": token, "password_set": False}) == []
    assert _differences(client.get(f"{BASE}/webhook-token").json(), {"token": token, "password_set": False}) == []

    replaced = client.post(f"{BASE}/webhook-token/regenerate")
    new = replaced.json()["token"]
    assert replaced.status_code == 200 and len(new) >= 32 and new != token
    assert _differences(replaced.json(), {"success": True, "token": new, "password_set": False}) == []
    assert client.get(f"{BASE}/webhook-token").json()["token"] == new


def test_the_webhook_token_says_when_a_password_is_set(client, test_db):
    set_password(test_db, "secret123")
    test_db.commit()
    signed_in = {"Authorization": "Bearer secret123"}
    read = client.get(f"{BASE}/webhook-token", headers=signed_in).json()
    assert _differences(read, {"token": read["token"], "password_set": True}) == []
    replaced = client.post(f"{BASE}/webhook-token/regenerate", headers=signed_in).json()
    assert _differences(replaced, {"success": True, "token": replaced["token"], "password_set": True}) == []


# ---------------------------------------------------------------- webhook and manual settings


def test_a_fresh_install_answers_the_default_webhook_and_manual_settings(client):
    assert _differences(client.get(f"{BASE}/webhook-settings").json(), _FRESH_WEBHOOK) == []
    assert _differences(client.get(f"{BASE}/manual-settings").json(), _FRESH_MANUAL) == []


def test_saved_webhook_settings_are_answered_back_within_their_limits(client):
    sent = {
        "enabled": False, "remove_overlay_label": False, "artwork": True, "cards": True, "rename_then_upload": False,
        "adopt_existing_processed": False, "retry_attempts": 7, "retry_delay_seconds": 45, "upload_delay_ms": 250,
    }
    saved = client.post(f"{BASE}/webhook-settings", json=sent)
    assert saved.status_code == 200 and _differences(saved.json(), {"success": True, **sent}) == []
    assert _differences(client.get(f"{BASE}/webhook-settings").json(), sent) == []
    # Each switch is its own: the cards one goes off and the artwork one stays on
    assert _differences(client.post(f"{BASE}/webhook-settings", json={**sent, "cards": False}).json(), {"success": True, **sent, "cards": False}) == []

    # Only "enabled" has to be sent; the rest fall back, and a number outside its limits is brought inside
    assert _differences(client.post(f"{BASE}/webhook-settings", json={"enabled": True}).json(), {"success": True, **_FRESH_WEBHOOK}) == []
    high = client.post(f"{BASE}/webhook-settings", json={"enabled": True, "retry_attempts": 99, "retry_delay_seconds": 999, "upload_delay_ms": -5}).json()
    assert (high["retry_attempts"], high["retry_delay_seconds"], high["upload_delay_ms"]) == (20, 120, 0)
    low = client.post(f"{BASE}/webhook-settings", json={"enabled": True, "retry_attempts": 0, "retry_delay_seconds": -3}).json()
    assert (low["retry_attempts"], low["retry_delay_seconds"]) == (1, 1)
    assert client.post(f"{BASE}/webhook-settings", json={}).status_code == 422


def test_saved_manual_settings_are_answered_back(client):
    sent = {
        "dry_run": False, "reapply": True, "remove_overlay_label": True, "sync_before_upload": True, "rename_before_upload": False,
        "border_before_upload": True, "upload_delay_ms": 125, "upload_artwork": True, "upload_cards": True,
    }
    saved = client.post(f"{BASE}/manual-settings", json=sent)
    assert saved.status_code == 200 and _differences(saved.json(), {"success": True, **sent}) == []
    assert _differences(client.get(f"{BASE}/manual-settings").json(), sent) == []
    assert _differences(client.post(f"{BASE}/manual-settings", json={**sent, "upload_cards": False}).json(), {"success": True, **sent, "upload_cards": False}) == []
    # Nothing has to be sent: each option falls back to its own default
    assert _differences(client.post(f"{BASE}/manual-settings", json={"upload_delay_ms": -5}).json(), {"success": True, **_FRESH_MANUAL, "upload_delay_ms": 0}) == []


def test_stored_settings_with_odd_values_are_read_by_the_same_rules(client, test_db):
    _store(
        test_db, plex_webhook_enabled=" TRUE ", plex_webhook_artwork="yes", plex_webhook_retry_attempts="many", plex_webhook_retry_delay_seconds="500",
        plex_webhook_upload_delay_ms="soon", asset_upload_manual_dry_run="False", asset_upload_manual_upload_delay_ms="-20",
    )
    assert _differences(client.get(f"{BASE}/webhook-settings").json(), {**_FRESH_WEBHOOK, "retry_delay_seconds": 120}) == []
    assert _differences(client.get(f"{BASE}/manual-settings").json(), {**_FRESH_MANUAL, "dry_run": False, "upload_delay_ms": 0}) == []


# ---------------------------------------------------------------- the page's own libraries


def _library(title, key, kind="movie", enabled=True):
    return {"title": title, "key": key, "type": kind, "enabled": enabled}


def test_a_fresh_install_has_no_libraries_of_the_pages_own(client, test_db):
    assert _differences(client.get(f"{BASE}/library-override").json(), {"enabled": False, "configs": [], "global_configs": []}) == []
    for junk in ("not json", ["a list"], {"enabled": 1, "configs": "not a list"}):
        test_db.query(Setting).filter(Setting.key == "asset_upload_library_override").delete()
        _store(test_db, asset_upload_library_override=junk)
        expected = {"enabled": isinstance(junk, dict), "configs": [], "global_configs": []}
        assert _differences(client.get(f"{BASE}/library-override").json(), expected) == []


def test_the_pages_own_libraries_are_answered_beside_the_shared_ones_movies_and_shows_only(client, test_db):
    _store(test_db, plex_library_config=[
        {"instance_name": "Plex", "libraries": [_library("Movies", 1), _library("Music", 9, "artist"), _library("Shows", "2", "show", False)]},
        {"instance_name": "Jellyfin", "libraries": []},
    ])
    sent = {"enabled": True, "configs": [
        {"instance_name": "Plex", "libraries": [_library("Movies", "1"), _library("Photos", "7", "photo"), _library("4K", "abc-def", "movie", False)]},
    ]}
    shared = [
        {"instance_name": "Plex", "libraries": [_library("Movies", 1), _library("Shows", "2", "show", False)]},
        {"instance_name": "Jellyfin", "libraries": []},
    ]
    own = [{"instance_name": "Plex", "libraries": [_library("Movies", "1"), _library("4K", "abc-def", "movie", False)]}]

    saved = client.post(f"{BASE}/library-override", json=sent)
    assert saved.status_code == 200 and _differences(saved.json(), {"success": True, "enabled": True, "configs": own, "global_configs": shared}) == []
    assert _differences(client.get(f"{BASE}/library-override").json(), {"enabled": True, "configs": own, "global_configs": shared}) == []
    assert _differences(client.post(f"{BASE}/library-override", json={"enabled": False}).json(), {"success": True, "enabled": False, "configs": [], "global_configs": shared}) == []
    assert client.post(f"{BASE}/library-override", json={"configs": []}).status_code == 422


def test_a_library_saved_before_types_were_kept_is_listed_with_no_type(client, test_db):
    untyped = {"title": "Movies", "key": "1", "enabled": True}
    _store(test_db, plex_library_config=[{"instance_name": "Plex", "libraries": [untyped]}])
    _store(test_db, asset_upload_library_override={"enabled": True, "configs": [{"instance_name": "Plex", "libraries": [untyped]}]})
    listed = [{"instance_name": "Plex", "libraries": [{**untyped, "type": None}]}]
    assert _differences(client.get(f"{BASE}/library-override").json(), {"enabled": True, "configs": listed, "global_configs": listed}) == []


# ---------------------------------------------------------------- webhook counts

_NO_WEBHOOKS_YET = {
    "received": 0, "queued": 0, "duplicates": 0, "joined": 0, "skipped_test": 0, "skipped_ignored": 0, "skipped_cached": 0,
    "skipped_no_asset": 0, "rejected_disabled": 0, "parse_errors": 0, "internal_errors": 0,
    "last_event_at": None, "last_queued_at": None, "last_error": None, "unknown_instance_tokens": {},
}
_COUNTED = {
    "received": 9, "queued": 4, "duplicates": 2, "joined": 1, "skipped_test": 1, "parse_errors": 1,
    "last_event_at": "2026-12-01T10:00:00+00:00", "last_queued_at": "2026-12-01T09:00:00+00:00",
    "last_error": "Missing media title in payload.",
    "unknown_instance_tokens": {"Old Radarr": {"count": 3, "source": "radarr", "last_seen": "2026-12-01T10:00:00+00:00"}},
}


def test_the_webhook_counts_start_at_nothing(client):
    counts = client.get(f"{BASE}/webhook-stats")
    assert counts.status_code == 200 and _differences(counts.json(), _NO_WEBHOOKS_YET) == []


@pytest.mark.parametrize("kept", ["not json", "[1, 2]"])
def test_webhook_counts_that_cannot_be_read_are_answered_as_nothing_yet(client, test_db, kept):
    _store(test_db, plex_webhook_stats=kept)
    assert _differences(client.get(f"{BASE}/webhook-stats").json(), _NO_WEBHOOKS_YET) == []


def test_the_webhook_counts_are_answered_as_kept_with_the_missing_ones_at_nothing(client, test_db):
    _store(test_db, plex_webhook_stats={**_COUNTED, "a_count_no_longer_kept": 5})
    assert _differences(client.get(f"{BASE}/webhook-stats").json(), {**_NO_WEBHOOKS_YET, **_COUNTED}) == []


def test_resetting_the_webhook_counts_answers_them_back_at_nothing(client, test_db):
    _store(test_db, plex_webhook_stats=_COUNTED)
    reset = client.post(f"{BASE}/webhook-stats/reset")
    assert reset.status_code == 200 and _differences(reset.json(), {"success": True, **_NO_WEBHOOKS_YET}) == []
    assert _differences(client.get(f"{BASE}/webhook-stats").json(), _NO_WEBHOOKS_YET) == []


# ---------------------------------------------------------------- webhook duplicate locks

_MATRIX_KEY = "Radarr 4K|radarr|download|movie|id|tmdb-603||the matrix.mkv"
_MATRIX = {
    "instance": "Radarr 4K", "source": "radarr", "event": "download", "media": "movie", "id": "tmdb-603", "title": "thematrix",
    "year": 1999, "season": None, "file": "the matrix.mkv",
}
_OFFICE = {
    "instance": None, "source": "sonarr", "event": "download", "media": "show", "id": None, "title": "theoffice", "year": 2005,
    "file": None,
}


def _locks(db):
    """Duplicate locks as the app keeps them: a movie, two seasons of a show (one with no year), one from an older version and one run out."""
    now = int(time.time())
    _store(db, plex_webhook_dedupe_cache={
        "_|sonarr|download|show|tt|theoffice|2005|3": {**_OFFICE, "season": 3, "ts": now - 60},
        _MATRIX_KEY: {**_MATRIX, "ts": now - 5},
        "_|sonarr|download|show|tt|theoffice||4": {**_OFFICE, "year": None, "season": 4, "ts": now - 90},
        "radarr:download:movie:heat:1995": now - 30,
        "_|radarr|download|movie|tt|heat|1995|": {**_MATRIX, "title": "heat", "ts": now - 700},
    })
    return now


def _seen(at):
    return datetime.fromtimestamp(at, timezone.utc).isoformat()


def _season_lock(season, at, year=2005):
    return {
        "instance": None, "source": "sonarr", "event_type": "download", "media_type": "show", "media_id": None, "title": "theoffice",
        "year": year, "season_number": season, "dedupe_key": f"_|sonarr|download|show|tt|theoffice|{year or ''}|{season}", "last_seen_at": _seen(at),
    }


def _movie_lock(at):
    return {
        "instance": "Radarr 4K", "source": "radarr", "event_type": "download", "media_type": "movie", "media_id": "tmdb-603",
        "title": "thematrix", "year": 1999, "season_number": None, "dedupe_key": _MATRIX_KEY, "last_seen_at": _seen(at),
    }


def test_the_duplicate_locks_still_held_are_listed_newest_first(client, test_db):
    now = _locks(test_db)
    held = client.get(f"{BASE}/webhook-dedupe/entries")
    assert held.status_code == 200 and _differences(held.json(), {
        "query": "", "media_type": None, "count": 3, "total": 3, "window_seconds": 600,
        "items": [_movie_lock(now - 5), _season_lock(3, now - 60), _season_lock(4, now - 90, year=None)],
    }) == []


def test_a_search_of_the_duplicate_locks_narrows_by_words_kind_and_count(client, test_db):
    now = _locks(test_db)

    def held(**query):
        return client.get(f"{BASE}/webhook-dedupe/entries", params=query).json()

    assert _differences(held(q="The Matrix"), {
        "query": "The Matrix", "media_type": None, "count": 1, "total": 1, "window_seconds": 600, "items": [_movie_lock(now - 5)],
    }) == []
    assert _differences(held(media_type=" Show ", limit=1), {
        "query": "", "media_type": "show", "count": 1, "total": 2, "window_seconds": 600, "items": [_season_lock(3, now - 60)],
    }) == []
    assert held(media_type="")["media_type"] is None
    assert (held(limit=0)["count"], held(limit=2)["count"], held(q="nothing like it")["items"]) == (1, 2, [])

    wrong_kind = client.get(f"{BASE}/webhook-dedupe/entries", params={"media_type": "episode"})
    assert (wrong_kind.status_code, wrong_kind.json()) == (400, {"detail": "media_type must be 'movie' or 'show'."})


def test_clearing_duplicate_locks_answers_how_many_went_and_how_many_are_left(client, test_db):
    _locks(test_db)

    def cleared(**body):
        answer = client.post(f"{BASE}/webhook-dedupe/clear", json=body)
        assert answer.status_code == 200
        return answer.json()

    def answered(removed, remaining, cleared_all=False):
        return {"success": True, "removed": removed, "remaining": remaining, "window_seconds": 600, "cleared_all": cleared_all}

    def left():
        test_db.expire_all()
        return sorted(json.loads(test_db.query(Setting).filter(Setting.key == "plex_webhook_dedupe_cache").one().value))

    # A lock goes only when every word the call gives fits it
    fits_no_lock = (
        {"instance": "Sonarr 4K"}, {"media_type": "show", "title": "The Matrix"}, {"title": "The Matrix", "year": 2003},
        {"source": "sonarr", "event_type": "grab"}, {"title": "The Office", "season_number": 5}, {"source": "radarr", "title": "The Office"},
    )
    for words in fits_no_lock:
        assert _differences(cleared(**words), answered(0, 4)) == []
    assert _differences(cleared(media_type=" Movie ", title=" The Matrix ", year=1999), answered(1, 3)) == []
    # The lock from an older version names no title, so it stays, and the one run out is dropped unseen
    assert left() == ["_|sonarr|download|show|tt|theoffice|2005|3", "_|sonarr|download|show|tt|theoffice||4", "radarr:download:movie:heat:1995"]

    assert _differences(cleared(title="The Office", season_number=3), answered(1, 2)) == []
    assert _differences(cleared(source=" SONARR ", event_type="Download"), answered(1, 1)) == []
    assert _differences(cleared(clear_all=True), answered(1, 0, cleared_all=True)) == []
    assert left() == []


def test_clearing_duplicate_locks_refuses_a_call_that_names_nothing_to_clear(client, test_db):
    _locks(test_db)
    nothing_named = {"detail": "Provide clear_all=true or at least one filter (instance/title/media_type/year/season/source/event_type)."}
    for answer in (client.post(f"{BASE}/webhook-dedupe/clear"), client.post(f"{BASE}/webhook-dedupe/clear", json={})):
        assert (answer.status_code, answer.json()) == (400, nothing_named)
    wrong_kind = client.post(f"{BASE}/webhook-dedupe/clear", json={"media_type": "episode", "title": "Pilot"})
    assert (wrong_kind.status_code, wrong_kind.json()) == (400, {"detail": "media_type must be 'movie' or 'show'."})
    assert client.get(f"{BASE}/webhook-dedupe/entries").json()["total"] == 3


# ---------------------------------------------------------------- the upload cache

_NOTHING_UPLOADED = {"entries_count": 0, "total_library_refs": 0, "total_edition_refs": 0, "entries": []}


def _uploaded(path, libraries=("Movies",), keys=(), rating_keys=(), editions=(), kinds=("movies",), file_hash=None):
    return AssetUploadRecord(
        file_path=path, file_hash=file_hash, uploaded_to_libraries=json.dumps(list(libraries)),
        uploaded_to_library_keys=json.dumps(list(keys)), uploaded_to_rating_keys=json.dumps(list(rating_keys)),
        uploaded_editions=json.dumps(list(editions)), uploaded_media_types=json.dumps(list(kinds)),
    )


def _three_uploads(db):
    db.add_all([
        _uploaded("/posters/Heat (1995).jpg", keys=["abc:/library/sections/1"], rating_keys=["101"], editions=["Director's Cut"], file_hash="f00d"),
        _uploaded("/posters/Dark (2017)/Season01.jpg", libraries=["TV Shows", "4K Shows"], keys=["jf1:lib9", "gone:5", "abc:/library/sections/7"], kinds=["seasons"]),
        _uploaded("/posters/Alien Collection.jpg", libraries=[], kinds=["collections"]),
    ])
    db.commit()


_HEAT = {
    "file_path": "/posters/Heat (1995).jpg", "uploaded_to_libraries": ["Movies"], "uploaded_to_library_keys": ["abc:/library/sections/1"],
    "uploaded_editions": ["Director's Cut"], "uploaded_media_types": ["movies"],
}
_DARK = {
    "file_path": "/posters/Dark (2017)/Season01.jpg", "uploaded_to_libraries": ["TV Shows", "4K Shows"],
    "uploaded_to_library_keys": ["jf1:lib9", "gone:5", "abc:/library/sections/7"], "uploaded_editions": [], "uploaded_media_types": ["seasons"],
}
_ALIEN = {
    "file_path": "/posters/Alien Collection.jpg", "uploaded_to_libraries": [], "uploaded_to_library_keys": [], "uploaded_editions": [],
    "uploaded_media_types": ["collections"],
}
_SERVERS_BY_ID = {
    "abc": {"type": "plex", "name": "main", "libraries": {"1": "Movies"}},
    "jf1": {"type": "jellyfin", "name": "Jellyfin", "libraries": {"lib9": "Films"}},
}


def test_an_upload_cache_with_nothing_in_it(client):
    cache = client.get(f"{BASE}/upload-cache")
    assert cache.status_code == 200 and _differences(cache.json(), _NOTHING_UPLOADED) == []
    assert _differences(client.get(f"{BASE}/upload-cache/entries").json(), {
        "query": "", "total": 0, "offset": 0, "limit": 25, "has_more": False, "entries": [],
    }) == []
    assert _differences(client.post(f"{BASE}/upload-cache/clear").json(), {
        **_NOTHING_UPLOADED, "success": True, "removed": 0, "cleared_file_path": None,
    }) == []


def test_the_upload_cache_answers_its_size_and_its_newest_files_with_the_titles_each_went_to(client, test_db):
    _three_uploads(test_db)
    test_db.add(AssetUploadRecord(file_path="/posters/Kept before lists.jpg"))
    test_db.commit()
    assert _differences(client.get(f"{BASE}/upload-cache").json(), {
        "entries_count": 4, "total_library_refs": 3, "total_edition_refs": 1,
        "entries": [
            {**_HEAT, "uploaded_to_rating_keys": ["101"], "file_hash": "f00d"},
            {**_DARK, "uploaded_to_rating_keys": []},
            {**_ALIEN, "uploaded_to_rating_keys": []},
            {
                "file_path": "/posters/Kept before lists.jpg", "uploaded_to_libraries": [], "uploaded_to_library_keys": [],
                "uploaded_to_rating_keys": [], "uploaded_editions": [], "uploaded_media_types": [],
            },
        ],
    }) == []


def test_the_upload_cache_answers_only_its_ten_newest_files_oldest_first(client, test_db):
    test_db.add_all([_uploaded(f"/posters/Movie {number}.jpg") for number in range(12)])
    test_db.commit()
    cache = client.get(f"{BASE}/upload-cache").json()
    assert (cache["entries_count"], cache["total_library_refs"], cache["total_edition_refs"]) == (12, 12, 0)
    assert [entry["file_path"] for entry in cache["entries"]] == [f"/posters/Movie {number}.jpg" for number in range(2, 12)]


def test_the_upload_cache_names_each_files_libraries_by_server_once_the_servers_are_known(client, test_db):
    _three_uploads(test_db)
    _store(test_db, media_server_id_map=_SERVERS_BY_ID)
    by_server = [["Movies (Plex 'main')"], ["Films (Jellyfin)", "Plex 'main'"], []]
    newest = [
        {**_HEAT, "uploaded_to_rating_keys": ["101"], "file_hash": "f00d", "server_libraries": by_server[0]},
        {**_DARK, "uploaded_to_rating_keys": [], "server_libraries": by_server[1]},
        {**_ALIEN, "uploaded_to_rating_keys": [], "server_libraries": by_server[2]},
    ]
    assert _differences(client.get(f"{BASE}/upload-cache").json()["entries"], newest) == []
    listed = client.get(f"{BASE}/upload-cache/entries").json()
    assert _differences(listed["entries"], [{**entry, "server_libraries": names} for entry, names in zip([_HEAT, _DARK, _ALIEN], by_server)]) == []
    assert _differences(client.post(f"{BASE}/upload-cache/clear", json={"file_path": "/posters/Nothing.jpg"}).json()["entries"], newest) == []


def test_the_upload_cache_is_listed_a_page_at_a_time_and_searched_by_any_of_its_words(client, test_db):
    _three_uploads(test_db)

    def listed(**query):
        return client.get(f"{BASE}/upload-cache/entries", params=query).json()

    assert _differences(listed(limit=2), {"query": "", "total": 3, "offset": 0, "limit": 2, "has_more": True, "entries": [_HEAT, _DARK]}) == []
    assert _differences(listed(limit=2, offset=2), {"query": "", "total": 3, "offset": 2, "limit": 2, "has_more": False, "entries": [_ALIEN]}) == []
    assert _differences(listed(q=" SEASONS "), {"query": " SEASONS ", "total": 1, "offset": 0, "limit": 25, "has_more": False, "entries": [_DARK]}) == []
    assert [entry["file_path"] for entry in listed(q="4k shows")["entries"]] == ["/posters/Dark (2017)/Season01.jpg"]
    assert [entry["file_path"] for entry in listed(q="director's")["entries"]] == ["/posters/Heat (1995).jpg"]
    assert [entry["file_path"] for entry in listed(q="COLLECTIONS")["entries"]] == ["/posters/Alien Collection.jpg"]
    assert (listed(limit=0)["limit"], listed(limit=999)["limit"], listed(offset=-5)["offset"], listed(offset=7)["entries"]) == (1, 200, 0, [])


def test_clearing_the_upload_cache_answers_how_many_files_went_and_the_cache_as_it_reads_now(client, test_db):
    _three_uploads(test_db)
    left = [{**_DARK, "uploaded_to_rating_keys": []}, {**_ALIEN, "uploaded_to_rating_keys": []}]

    def cleared(**body):
        return client.post(f"{BASE}/upload-cache/clear", json=body or None).json()

    assert _differences(cleared(file_path=" /posters/Heat (1995).jpg "), {
        "entries_count": 2, "total_library_refs": 2, "total_edition_refs": 0, "entries": left,
        "success": True, "removed": 1, "cleared_file_path": "/posters/Heat (1995).jpg",
    }) == []
    assert _differences(cleared(file_path="/posters/Nothing.jpg"), {
        "entries_count": 2, "total_library_refs": 2, "total_edition_refs": 0, "entries": left,
        "success": True, "removed": 0, "cleared_file_path": "/posters/Nothing.jpg",
    }) == []
    assert _differences(client.get(f"{BASE}/upload-cache").json(), {"entries_count": 2, "total_library_refs": 2, "total_edition_refs": 0, "entries": left}) == []
    assert _differences(cleared(), {**_NOTHING_UPLOADED, "success": True, "removed": 2, "cleared_file_path": None}) == []
    assert test_db.query(AssetUploadRecord).count() == 0


def test_clearing_one_file_of_a_big_upload_cache_answers_only_its_ten_newest_files(client, test_db):
    test_db.add_all([_uploaded(f"/posters/Movie {number}.jpg") for number in range(13)])
    test_db.commit()
    cleared = client.post(f"{BASE}/upload-cache/clear", json={"file_path": "/posters/Movie 12.jpg"}).json()
    assert (cleared["removed"], cleared["entries_count"], cleared["total_library_refs"]) == (1, 12, 12)
    assert [entry["file_path"] for entry in cleared["entries"]] == [f"/posters/Movie {number}.jpg" for number in range(2, 12)]
