"""Later episodes of a season a webhook job is on, or has just handled: they reach a job
instead of being dropped as repeats, and that job leaves the season's posters alone."""

import json
import threading
import time
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import modules.upload as upload_module
from database import Base
from core.job_cancel import JobCancelled
from models.job import Job
from models.setting import Setting
from services.asset_upload import AssetUploadService
from tests.test_asset_upload_webhook_jobs import (
    _BadgingFakeService,
    _CardFakeService,
    _capture_notifications,
    _card,
    _card_upload_result,
    _cards_switch,
    _queue_webhook_job,
    _title_server,
    _TitleHook,
)

WEBHOOK = "/api/posterflow/asset-upload/webhook"


def _season(test_db, payload):
    """The record of the season a queued payload belongs to, as the database holds it."""
    test_db.expire_all()
    saved = test_db.query(Setting).filter(Setting.key == upload_module.SETTING_PLEX_WEBHOOK_SEASON_JOBS).one()
    return json.loads(saved.value)["seasons"][payload["season_claim"][0]]


def _episode(number, *, season=2, file=None):
    payload = {"eventType": "Download", "series": {"title": "Andor", "year": 2022, "tvdbId": 393189},
               "episodes": [{"seasonNumber": season, "episodeNumber": number}]}
    if file:
        payload["episodeFile"] = {"path": f"/tv/Andor/{file}"}
    return payload


def _submitted(monkeypatch):
    """The payloads of the jobs the routes and the jobs themselves queue."""
    payloads = []
    monkeypatch.setattr("core.job_queue.job_queue.submit", lambda _run, _id, _job_id, parsed, *_args, **_kwargs: payloads.append(parsed))
    return payloads


def _stats(client):
    return client.get("/api/posterflow/asset-upload/webhook-stats").json()


def test_a_later_episode_goes_to_the_job_that_is_on_its_season(client, test_db, monkeypatch):
    _cards_switch(test_db)
    queued = _submitted(monkeypatch)

    assert client.post(WEBHOOK, json=_episode(5)).json()["queued"] is True
    later = client.post(WEBHOOK, json=_episode(6)).json()
    assert later == {"success": True, "queued": False, "joined": True, "message": "S02E06 added to the webhook job on that season."}
    again = client.post(WEBHOOK, json=_episode(6)).json()   # the same episode from the same file is still a repeat
    assert again["queued"] is False and again["duplicate"] is True
    stats = _stats(client)
    assert (stats["received"], stats["queued"], stats["joined"], stats["duplicates"]) == (3, 1, 1, 1)

    # The job picks the episode up when it starts its work, once.
    assert len(queued) == 1
    assert upload_module._merge_late_episodes(test_db, queued[0]) == [[2, 6]]
    assert queued[0]["imported_episodes"] == [[2, 5], [2, 6]]
    assert upload_module._merge_late_episodes(test_db, queued[0]) == []


def test_a_later_episode_gets_a_job_for_itself_once_the_seasons_job_is_done(client, test_db, monkeypatch):
    _cards_switch(test_db)
    queued = _submitted(monkeypatch)

    client.post(WEBHOOK, json=_episode(5))
    assert upload_module._close_webhook_season(test_db, queued[0], settled=True) is None

    assert client.post(WEBHOOK, json=_episode(6)).json()["queued"] is True
    assert queued[1]["episodes_only"] is True and queued[1]["imported_episodes"] == [[2, 6]]
    # While that job runs the next episode joins it; what it never looked at gets a job after it.
    assert client.post(WEBHOOK, json=_episode(7)).json()["joined"] is True
    follow = upload_module._close_webhook_season(test_db, queued[1], settled=True)
    assert follow["imported_episodes"] == [[2, 7]] and follow["episodes_only"] is True and follow["title"] == "Andor"
    assert client.post(WEBHOOK, json=_episode(8)).json()["joined"] is True   # the season stays with that next job
    assert upload_module._merge_late_episodes(test_db, follow) == [[2, 8]]


def test_a_media_servers_own_message_about_a_later_episode_joins_the_job_too(client, test_db, monkeypatch):
    _cards_switch(test_db)
    queued = _submitted(monkeypatch)

    def plex(number):
        metadata = {"type": "episode", "ratingKey": f"90{number}", "grandparentRatingKey": "201", "grandparentTitle": "Andor", "parentIndex": 2, "index": number}
        body = {"event": "library.new", "Server": {"title": "plexy", "uuid": "machine1"}, "Metadata": metadata}
        return client.post(f"{WEBHOOK}/plex", data={"payload": json.dumps(body)}).json()

    def jellyfin(number, **fields):
        body = {"NotificationType": "ItemAdded", "ServerId": "jf-1", "ServerName": "jelly", "ItemType": "Episode", "ItemId": f"e{number}",
                "SeriesId": "s1", "SeriesName": "Andor", "SeasonNumber": 2, "EpisodeNumber": number, **fields}
        return client.post(f"{WEBHOOK}/jellyfin", content=json.dumps(body)).json()

    def tofa(*episodes):
        body = {"event": "episode.imported", "version": 2, "server": {"id": "tofa-1", "name": "tofy"},
                "data": {"media_id": "s1", "title": "Andor", "type": "show", "episodes": list(episodes)}}
        return client.post(f"{WEBHOOK}/tofa", content=json.dumps(body)).json()

    assert plex(5)["queued"] is True
    assert plex(6)["message"] == "S02E06 added to the webhook job on that season."
    assert plex(6)["duplicate"] is True
    assert upload_module._merge_late_episodes(test_db, queued[0]) == [[2, 6]]

    assert jellyfin(5)["queued"] is True
    assert jellyfin(6, EpisodeNumberEnd=7)["message"] == "S02E06, S02E07 added to the webhook job on that season."
    assert upload_module._merge_late_episodes(test_db, queued[1]) == [[2, 6], [2, 7]]

    assert tofa({"season": 2, "episode": 5})["queued"] is True
    assert tofa({"season": 2, "episode": 6}, {"season": 2, "episode": 7, "episode_end": 8})["message"] == "S02E06, S02E07, S02E08 added to the webhook job on that season."
    assert upload_module._merge_late_episodes(test_db, queued[2]) == [[2, 6], [2, 7], [2, 8]]
    assert [job["source"] for job in queued] == ["plex", "jellyfin", "tofa"]


def test_a_job_that_failed_leaves_the_posters_to_the_next_episodes_job(client, test_db, monkeypatch):
    _cards_switch(test_db)
    queued = _submitted(monkeypatch)

    client.post(WEBHOOK, json=_episode(5))
    client.post(WEBHOOK, json=_episode(6))
    follow = upload_module._close_webhook_season(test_db, queued[0], settled=False)
    assert follow["imported_episodes"] == [[2, 6]] and follow["episodes_only"] is False
    upload_module._close_webhook_season(test_db, follow, settled=False)
    assert client.post(WEBHOOK, json=_episode(7)).json()["queued"] is True
    assert queued[1]["episodes_only"] is False


def test_a_stopped_job_lets_its_late_episodes_go(client, test_db, monkeypatch):
    _cards_switch(test_db)
    queued = _submitted(monkeypatch)

    client.post(WEBHOOK, json=_episode(5))
    client.post(WEBHOOK, json=_episode(6))
    assert upload_module._close_webhook_season(test_db, queued[0], chain=False) is None
    assert _season(test_db, queued[0])["busy"] is False


def test_an_episode_imported_again_from_another_file_is_new_work(client, test_db, monkeypatch):
    _cards_switch(test_db)
    queued = _submitted(monkeypatch)

    client.post(WEBHOOK, json=_episode(5, file="Andor - S02E05 [720p].mkv"))
    assert client.post(WEBHOOK, json=_episode(5, file="Andor - S02E05 [720p].mkv")).json()["duplicate"] is True
    assert client.post(WEBHOOK, json=_episode(5, file="Andor - S02E05 [1080p].mkv")).json()["joined"] is True
    assert upload_module._merge_late_episodes(test_db, queued[0]) == []   # the job has that episode already
    assert [Path(path).name for path in queued[0]["episode_files"]] == ["Andor - S02E05 [720p].mkv", "Andor - S02E05 [1080p].mkv"]


def test_a_job_stopped_while_it_was_queued_does_not_keep_its_season(client, test_db, monkeypatch):
    _cards_switch(test_db)
    queued = _submitted(monkeypatch)

    job_id = client.post(WEBHOOK, json=_episode(5)).json()["job_id"]
    test_db.query(Job).filter(Job.id == job_id).update({"status": "cancelled"})
    test_db.commit()
    assert client.post(WEBHOOK, json=_episode(6)).json()["queued"] is True
    assert queued[1]["episodes_only"] is False   # nobody did the season's posters


def test_later_episodes_stay_repeats_when_there_is_nothing_to_do_for_an_episode(client, test_db, monkeypatch):
    """No episode cards are sent and Overlays does not badge the servers' own cards."""
    queued = _submitted(monkeypatch)

    assert client.post(WEBHOOK, json=_episode(5)).json()["queued"] is True
    assert client.post(WEBHOOK, json=_episode(6)).json()["duplicate"] is True
    assert len(queued) == 1 and _stats(client)["joined"] == 0


def test_a_card_overlay_that_badges_the_servers_own_cards_is_reason_enough(test_db):
    from services.overlays.config import SETTING_OVERLAYS_CONFIG, default_config
    from services.overlays.registry import all_types

    def saved(canvas, **switches):
        config = default_config()
        config.update({"enabled": True, "badge_server_cards": True, **switches})
        key = next(key for key, kind in all_types().items() if canvas in kind.canvases())
        config["types"][key] = {"enabled": True, "overlays": [{"name": "One", "canvas": canvas}]}
        test_db.query(Setting).filter(Setting.key == SETTING_OVERLAYS_CONFIG).delete()
        test_db.add(Setting(key=SETTING_OVERLAYS_CONFIG, value=json.dumps(config)))
        test_db.commit()
        return upload_module._late_episodes_matter(test_db)

    assert upload_module._late_episodes_matter(test_db) is False
    assert saved("card") is True
    assert saved("poster") is False                       # no overlay badges a card
    assert saved("card", badge_server_cards=False) is False
    assert saved("card", enabled=False) is False


def test_a_webhook_after_the_window_takes_the_episodes_still_waiting_for_a_queued_job(test_db):
    first = upload_module._parse_arr_webhook_payload(_episode(5))
    upload_module._claim_webhook_season(test_db, first)
    _cards_switch(test_db)
    assert upload_module._late_webhook_episodes(test_db, upload_module._parse_arr_webhook_payload(_episode(6))) == upload_module.LATE_HANDED

    fresh = upload_module._parse_arr_webhook_payload(_episode(7))
    upload_module._claim_webhook_season(test_db, fresh)
    assert upload_module._merge_late_episodes(test_db, first) == []          # the season is the newer job's now
    assert upload_module._merge_late_episodes(test_db, fresh) == [[2, 6]]
    assert upload_module._close_webhook_season(test_db, first, settled=True) is None
    assert _season(test_db, fresh)["busy"] is True


# ── the season records are in the database, for the web app and the jobs alike ──

@pytest.fixture
def own_database(tmp_path):
    """A database file of its own, so each session here has a real connection and its commits are real."""
    engine = create_engine(f"sqlite:///{tmp_path / 'seasons.db'}", connect_args={"check_same_thread": False, "timeout": 30})
    Base.metadata.create_all(bind=engine, tables=[Setting.__table__, Job.__table__])
    Session = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    setup = Session()
    _cards_switch(setup)
    setup.close()
    yield Session
    engine.dispose()


def test_the_seasons_are_kept_in_the_database_and_nowhere_in_the_apps_memory(own_database):
    """What the web app notes down, a job in another process reads: both have only the database in common."""
    web, job = own_database(), own_database()
    first = upload_module._parse_arr_webhook_payload(_episode(5))
    upload_module._claim_webhook_season(web, first)
    web.add(Job(id=41, job_type="asset_upload_webhook", status="pending", progress=0, message="Queued"))
    web.commit()
    upload_module._webhook_season_job(web, first, 41)
    assert upload_module._late_webhook_episodes(web, upload_module._parse_arr_webhook_payload(_episode(6))) == upload_module.LATE_HANDED

    assert not hasattr(upload_module, "_SEASON_JOBS")
    saved = json.loads(job.query(Setting.value).filter(Setting.key == upload_module.SETTING_PLEX_WEBHOOK_SEASON_JOBS).scalar())
    assert saved["claims"] == 1
    assert saved["seasons"][first["season_claim"][0]] == {
        "claim": 1, "job": 41, "busy": True, "settled": False, "seen": {"2:5": "", "2:6": ""}, "late": {"2:6": ""}, "at": saved["seasons"][first["season_claim"][0]]["at"]}

    queued = json.loads(json.dumps(first))  # the job's payload, as it comes back from its row
    assert upload_module._merge_late_episodes(job, queued) == [[2, 6]]
    assert queued["imported_episodes"] == [[2, 5], [2, 6]]
    follow = upload_module._close_webhook_season(job, queued, settled=True)
    assert follow is None

    # the web app sees the job's end the moment it is saved
    assert upload_module._late_webhook_episodes(web, upload_module._parse_arr_webhook_payload(_episode(7))) == upload_module.LATE_EPISODES
    web.close(), job.close()


def test_the_internal_season_record_is_not_sent_with_the_settings():
    from api.settings import INTERNAL_SETTING_KEYS

    assert upload_module.SETTING_PLEX_WEBHOOK_SEASON_JOBS in INTERNAL_SETTING_KEYS


def test_a_claim_the_route_has_not_saved_yet_goes_when_the_route_fails(own_database, monkeypatch):
    """The route's claim is saved together with its job, so a job that could not be made leaves no season held."""
    import api.asset_upload as route_module

    db = own_database()
    parsed = upload_module._parse_arr_webhook_payload(_episode(5))

    def no_job(*_args, **_kwargs):
        raise RuntimeError("simulated job creation failure")

    monkeypatch.setattr(route_module, "create_job", no_job)
    with pytest.raises(RuntimeError):
        route_module._queue_webhook_job(db, parsed)
    assert db.query(Setting).filter(Setting.key == upload_module.SETTING_PLEX_WEBHOOK_SEASON_JOBS).count() == 0
    assert db.query(Setting).filter(Setting.key == upload_module.SETTING_PLEX_WEBHOOK_DEDUPE_CACHE).count() == 0

    # the same webhook again is new work, with the season its own
    monkeypatch.undo()
    monkeypatch.setattr("api.asset_upload.job_queue.submit", lambda *_args, **_kwargs: None)
    again = upload_module._parse_arr_webhook_payload(_episode(5))
    assert route_module._queue_webhook_job(db, again)["queued"] is True
    job = db.query(Job).one()
    saved = json.loads(db.query(Setting.value).filter(Setting.key == upload_module.SETTING_PLEX_WEBHOOK_SEASON_JOBS).scalar())
    assert saved["seasons"][again["season_claim"][0]]["job"] == job.id
    db.close()


def test_a_movie_job_never_touches_the_season_records(own_database):
    db = own_database()
    movie = {"media_type": "movie", "title": "Heat", "year": 1995, "tmdb_id": 949, "source": "radarr", "event_type": "download"}

    upload_module._claim_webhook_season(db, movie)
    upload_module._webhook_season_job(db, movie, 7)
    assert upload_module._merge_late_episodes(db, movie) == []
    assert upload_module._close_webhook_season(db, movie, settled=True) is None

    assert "season_claim" not in movie
    assert db.query(Setting).filter(Setting.key == upload_module.SETTING_PLEX_WEBHOOK_SEASON_JOBS).count() == 0
    db.close()


def test_no_episode_is_lost_when_webhooks_and_a_job_change_a_season_at_the_same_moment(own_database):
    """Webhook threads hand episodes over while the job on the season keeps taking them, each on its own
    connection: every episode ends up with the job or in the job that follows it, none in neither."""
    first = upload_module._parse_arr_webhook_payload(_episode(1))
    setup = own_database()
    upload_module._claim_webhook_season(setup, first)
    upload_module._webhook_season_job(setup, first, 1)
    setup.add(Job(id=1, job_type="asset_upload_webhook", status="running", progress=0, message="Running"))
    setup.commit()
    setup.close()
    numbers = list(range(2, 62))
    handed, errors, start = [], [], threading.Barrier(5)

    def webhooks(mine):
        db = own_database()
        try:
            start.wait(10)
            for number in mine:
                handed.append((number, upload_module._late_webhook_episodes(db, upload_module._parse_arr_webhook_payload(_episode(number)))))
        except Exception as error:  # pragma: no cover
            errors.append(error)
        finally:
            db.close()

    taken = []

    def job():
        db = own_database()
        try:
            start.wait(10)
            for _ in range(40):
                taken.extend(pair[1] for pair in upload_module._merge_late_episodes(db, first))
                time.sleep(0.002)
        except Exception as error:  # pragma: no cover
            errors.append(error)
        finally:
            db.close()

    threads = [threading.Thread(target=webhooks, args=(numbers[index::4],)) for index in range(4)] + [threading.Thread(target=job)]
    [thread.start() for thread in threads]
    [thread.join(60) for thread in threads]

    assert errors == [] and not any(thread.is_alive() for thread in threads)
    assert sorted(number for number, _answer in handed) == numbers and {answer for _number, answer in handed} == {upload_module.LATE_HANDED}

    end = own_database()
    follow = upload_module._close_webhook_season(end, first, settled=True)
    left = [pair[1] for pair in follow["imported_episodes"]] if follow else []
    end.close()
    assert sorted(taken + left) == numbers  # each exactly once
    assert first["imported_episodes"] == [[2, 1], *[[2, number] for number in taken]]


# ── the jobs ────────────────────────────────────────────────────────────────

_PAYLOAD = {"media_type": "show", "title": "Andor", "year": 2022, "season_number": 2, "tvdb_id": 393189,
            "source": "sonarr", "event_type": "download", "imported_episodes": [[2, 5]]}


def _held(test_db, payload):
    """A payload whose job has its season, as the route leaves it."""
    payload = dict(payload)
    upload_module._claim_webhook_season(test_db, payload)
    return payload


def _hand_over(test_db, number):
    late = dict(_PAYLOAD, imported_episodes=[[2, number]])
    return upload_module._late_webhook_episodes(test_db, late)


def _posters_done():
    return {"is_single_target_fully_cached": lambda self, **_kw: True, "is_series_show_poster_cached": lambda self, **_kw: True}


def _badging_fake(monkeypatch, outcomes, **members):
    fake = type("_Fake", (_BadgingFakeService,), {"outcomes": outcomes, "looks": [], "searches": [], "uploads": [], **members})
    monkeypatch.setattr("modules.upload.AssetUploadService", fake)
    return fake


def test_a_job_takes_the_episodes_handed_to_it_before_it_set_to_work(test_db, monkeypatch):
    _cards_switch(test_db)
    queued = _submitted(monkeypatch)
    job_id = _queue_webhook_job(test_db, monkeypatch)
    payload = _held(test_db, _PAYLOAD)
    assert _hand_over(test_db, 6) == upload_module.LATE_HANDED
    fake = _badging_fake(monkeypatch, [{"cards": 2}], **_posters_done())

    upload_module.run_plex_webhook_background_job(job_id, payload, False, False, 3, 1)

    assert test_db.query(Job).filter(Job.id == job_id).first().status == "completed"
    assert fake.looks[0]["imported_episodes"] == [[2, 5], [2, 6]] and fake.looks[0]["episodes_only"] is False
    assert queued == []
    entry = _season(test_db, payload)
    assert entry["busy"] is False and entry["settled"] is True


def test_episodes_that_come_in_while_a_job_runs_get_a_job_right_after_it(test_db, monkeypatch):
    _cards_switch(test_db)
    queued = _submitted(monkeypatch)
    job_id = _queue_webhook_job(test_db, monkeypatch)
    payload = _held(test_db, _PAYLOAD)

    def look(self, **target):
        self.looks.append(target)
        assert _hand_over(test_db, 6) == upload_module.LATE_HANDED and _hand_over(test_db, 7) == upload_module.LATE_HANDED
        return {"posters": 0, "cards": 1, "failed": 0, "waiting": {}}

    _badging_fake(monkeypatch, [{}], badge_target_server_images=look, **_posters_done())
    upload_module.run_plex_webhook_background_job(job_id, payload, True, False, 3, 1)

    assert len(queued) == 1
    follow = queued[0]
    assert follow["imported_episodes"] == [[2, 6], [2, 7]] and follow["episodes_only"] is True
    next_job = test_db.query(Job).filter(Job.id != job_id).one()
    assert next_job.status == "pending" and next_job.message == "Queued webhook upload for Andor S02E06, S02E07"
    entry = _season(test_db, payload)
    assert entry["busy"] is True and entry["job"] == next_job.id and entry["claim"] == follow["season_claim"][1]


def test_a_stopped_job_queues_nothing_for_the_episodes_it_was_handed(test_db, monkeypatch):
    _cards_switch(test_db)
    queued = _submitted(monkeypatch)
    job_id = _queue_webhook_job(test_db, monkeypatch)
    monkeypatch.setattr("modules.upload.finalize_job_cancelled", lambda *_args, **_kwargs: None)
    payload = _held(test_db, _PAYLOAD)

    def stopped(self, **_target):
        _hand_over(test_db, 6)
        raise JobCancelled()

    _badging_fake(monkeypatch, [{}], badge_target_server_images=stopped, **_posters_done())
    with pytest.raises(JobCancelled):
        upload_module.run_plex_webhook_background_job(job_id, payload, False, False, 3, 1)

    assert queued == [] and _season(test_db, payload)["busy"] is False


def _never(what):
    def refuse(self, **_kwargs):
        raise AssertionError(f"an episodes-only job must not {what}")
    return refuse


_EPISODES_ONLY = dict(_PAYLOAD, imported_episodes=[[2, 6], [2, 7]], episodes_only=True)


def test_an_episodes_only_job_badges_its_episodes_and_leaves_the_posters_alone(test_db, monkeypatch):
    job_id = _queue_webhook_job(test_db, monkeypatch)
    sent = _capture_notifications(monkeypatch)
    fake = _badging_fake(
        monkeypatch, [{"cards": 2}],
        is_single_target_fully_cached=_never("check the season's poster"), is_series_show_poster_cached=_never("check the show's poster"),
        run_single_upload=_never("upload when card uploads are off"),
    )
    monkeypatch.setattr("modules.upload._run_webhook_preupload_rename_pass", lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("no rename pass")))

    upload_module.run_plex_webhook_background_job(job_id, dict(_EPISODES_ONLY), False, True, 3, 1)

    job = test_db.query(Job).filter(Job.id == job_id).first()
    assert job.status == "completed"
    assert job.message == "Webhook episodes complete: Andor S02E06, S02E07: badged 2 episode cards on the image the server has"
    assert len(fake.looks) == 1
    look = fake.looks[0]
    assert look["episodes_only"] is True and look["imported_episodes"] == [[2, 6], [2, 7]] and look["season_number"] == 2
    assert sent == []


def test_an_episodes_only_job_waits_for_an_episode_the_server_has_not_scanned(test_db, monkeypatch):
    job_id = _queue_webhook_job(test_db, monkeypatch)
    waiting = {"waiting": {"S02E07": ["Plex 'plexy'"]}}
    fake = _badging_fake(monkeypatch, [{"cards": 1, **waiting}, waiting, {"cards": 1}])

    upload_module.run_plex_webhook_background_job(job_id, dict(_EPISODES_ONLY), False, False, 5, 1)

    job = test_db.query(Job).filter(Job.id == job_id).first()
    assert len(fake.looks) == 3 and job.message.endswith("badged 2 episode cards on the image the server has")


def test_an_episodes_only_job_with_nothing_left_to_do_says_so(test_db, monkeypatch):
    job_id = _queue_webhook_job(test_db, monkeypatch)
    _badging_fake(monkeypatch, [{}], wants=False)

    upload_module.run_plex_webhook_background_job(job_id, dict(_EPISODES_ONLY), False, False, 3, 1)

    assert test_db.query(Job).filter(Job.id == job_id).first().message == "Webhook episodes complete: Andor S02E06, S02E07: nothing new to send or badge"


def test_an_episodes_only_job_sends_the_cards_of_its_episodes_and_no_poster(test_db, monkeypatch):
    _cards_switch(test_db)
    job_id = _queue_webhook_job(test_db, monkeypatch)
    sent = _capture_notifications(monkeypatch)
    runs: list = []

    class _Fake(_CardFakeService):
        is_single_target_fully_cached = _never("check the season's poster")
        is_series_show_poster_cached = _never("check the show's poster")

        def run_single_upload(self, **kwargs):
            runs.append(kwargs)
            if len(runs) == 1:   # the server has scanned the first of the two
                _Fake.sent = {_card(2, 6)["path"]}
                # one card file, sent to two servers
                return _card_upload_result(posters=0, artwork={"scanned": 2, "matched": 2, "uploaded": 2, "uploaded_files": 1, "awaiting_plex": 1, "by_type": {"card": 1}})
            _Fake.sent = {_card(2, 6)["path"], _card(2, 7)["path"]}
            return _card_upload_result(posters=0, artwork={"scanned": 2, "matched": 2, "uploaded": 1, "uploaded_files": 1, "already_current": 1, "by_type": {"card": 1}})

    _Fake.cards, _Fake.sent = [_card(2, 5), _card(2, 6), _card(2, 7)], {_card(2, 5)["path"]}
    monkeypatch.setattr("modules.upload.AssetUploadService", _Fake)

    upload_module.run_plex_webhook_background_job(job_id, dict(_EPISODES_ONLY), False, False, 4, 1)

    job = test_db.query(Job).filter(Job.id == job_id).first()
    assert job.status == "completed" and job.message == "Webhook episodes complete: Andor S02E06, S02E07: uploaded 2 episode cards"
    assert len(runs) == 2
    assert all(run["only_episodes"] == [(2, 6), (2, 7)] and run["include_cards"] is True and run["season_number"] == 2 for run in runs)
    assert [n["description"] for n in sent] == ["Uploaded episode cards: Andor Season 02"]
    assert {f["name"]: f["value"] for f in sent[0]["fields"]}["Uploaded"] == "2 episode cards"


# ── the service ─────────────────────────────────────────────────────────────

def test_the_named_episodes_alone_are_handed_to_the_engine(test_db):
    service = AssetUploadService(test_db)
    plex = _title_server("plexy", "plex", "20", [(1, 1), (2, 4), (2, 5), (2, 6)])
    jelly = _title_server("jelly", "jellyfin", "j20", [(2, 4)])
    service._preflight_context_cache = (None, Path("/tmp"), {"movies": {}, "shows": {"id:tvdb:393189": [plex, jelly]}, "collections": {}}, [])
    hook = _TitleHook()   # no episode carries a badge yet
    service._overlay_hook = hook

    outcome = service.badge_target_server_images(media_type="show", title="Andor", year=2022, tvdb_id=393189, season_number=2,
                                                 imported_episodes=[[2, 6]], episodes_only=True)
    assert hook.handed == [("plexy", "episode", "20e26", "20")]   # no show poster, no season poster, no other episode
    assert outcome["waiting"] == {"S02E06": ["Jellyfin 'jelly'"]}


def test_a_single_upload_of_some_episodes_sends_their_cards_and_nothing_else(test_db, monkeypatch):
    service = AssetUploadService(test_db)
    posters = [{"asset_type": "season", "season_number": 2, "path": "/tmp/Andor (2022)/Season02.jpg", "media_key": "andor"}]
    cards = [dict(_card(2, number), artwork_type="card", media_key="andor") for number in (5, 6, 7)]
    logo = {"artwork_type": "logo", "path": "/tmp/Andor (2022)/logo.png", "media_key": "andor"}
    handled: dict = {}
    monkeypatch.setattr(service, "_prepare_upload_context", lambda: (None, Path("/tmp"), {"movies": {}, "shows": {}, "collections": {}}, {}))
    monkeypatch.setattr(service, "_get_local_assets", lambda _destination: posters)
    monkeypatch.setattr(service, "_local_art", lambda *_args, **_kwargs: [logo, *cards])
    monkeypatch.setattr(service, "_select_local_assets_for_target", lambda assets, **_kwargs: list(assets))
    monkeypatch.setattr(service, "_build_arr_availability_index", lambda *args, **kwargs: {})
    monkeypatch.setattr(service, "_process_assets_for_upload", lambda **kwargs: handled.setdefault("posters", kwargs["local_assets"]))
    monkeypatch.setattr(service, "_process_artwork_for_upload", lambda **kwargs: handled.setdefault("artwork", kwargs["artwork_assets"]))
    monkeypatch.setattr(service, "_persist_upload_cache", lambda: None)

    result = service.run_single_upload(media_type="show", title="Andor", year=2022, season_number=2,
                                       include_artwork=True, include_cards=True, only_episodes=[(2, 6), (2, 7)])
    assert result["success"] is True
    assert "posters" not in handled
    assert [(card["season_number"], card["episode_number"]) for card in handled["artwork"]] == [(2, 6), (2, 7)]


def test_an_episodes_only_job_runs_on_the_real_service(test_db, monkeypatch):
    """The job and the service agree on what they pass each other: only the search and the engine are stand-ins."""
    job_id = _queue_webhook_job(test_db, monkeypatch)
    plex = _title_server("plexy", "plex", "20", [(2, 5), (2, 6), (2, 7), (2, 8)])
    hook = _TitleHook()
    hook.flush = hook.log_summary = lambda: None
    handed: list = []

    def badge_on_server(items, dry_run=False):
        handed.extend((item.item_type, item.item_id) for item, _show in items)
        return {"posters": len([1 for item, _ in items if item.item_type != "episode"]), "cards": len([1 for item, _ in items if item.item_type == "episode"]), "failed": 0}

    hook.badge_on_server = badge_on_server

    class _Searched(AssetUploadService):
        def __init__(self, db, **kwargs):
            super().__init__(db, **kwargs)
            self._overlay_hook = hook

        def prepare_webhook_context(self, **_kwargs):
            self._preflight_context_cache = (None, Path("/tmp"), {"movies": {}, "shows": {"id:tvdb:393189": [plex]}, "collections": {}}, [])
            return None

        def webhook_found_servers(self):
            return ["Plex 'plexy' / TV Shows"]

        def webhook_pending_servers(self):
            return []

    monkeypatch.setattr("modules.upload.AssetUploadService", _Searched)
    upload_module.run_plex_webhook_background_job(job_id, dict(_EPISODES_ONLY), False, True, 3, 1)

    job = test_db.query(Job).filter(Job.id == job_id).first()
    assert job.status == "completed", job.message
    assert handed == [("episode", "20e26"), ("episode", "20e27")]
    assert job.message == "Webhook episodes complete: Andor S02E06, S02E07: badged 2 episode cards on the image the server has"
