"""The Maker Monitor: its settings, its routes and job, the library scan, the premiere checks and what is kept between runs."""
import json
import os
import threading
import time
from datetime import date, timedelta
from unittest.mock import MagicMock, patch

import pytest

from models.setting import Setting
from modules import maker_monitor
from modules.maker_monitor import (
    MAKER_MONITOR_ENDED_RECHECK_DAYS,
    SETTING_MAKER_MONITOR_CONFIG,
    SETTING_MAKER_MONITOR_LAST_RESULT,
    SETTING_MAKER_MONITOR_QUIET,
    SETTING_MAKER_MONITOR_STATUS_CACHE,
    MakerMonitorConfig,
    MakerMonitorLibraryResult,
    MakerMonitorRunResponse,
    MakerMonitorShowResult,
    MonitorRefused,
    SourceTally,
    StatusCache,
    _check_show_status,
    _fetch_discovery_items,
    _merge_recent_missing_items,
    _parse_bool,
    _parse_iso_date,
    _parse_non_negative_int,
    _parse_positive_int,
    _sanitize_drive_ids,
    _sanitize_monitor_config,
    _scan_library,
    _translate_year_season,
)


def _seed_tmdb_key(test_db, key: str = "testkey123") -> None:
    test_db.add(Setting(key="tmdb_api_key", value=key))
    test_db.commit()


def _tmdb_resp(json_data, status=200):
    m = MagicMock()
    m.status_code = status
    m.json.return_value = json_data
    m.headers = {}
    return m


# ---------------------------------------------------------------------------
# _parse_iso_date
# ---------------------------------------------------------------------------


def test_parse_iso_date_valid():
    result = _parse_iso_date("2026-05-04")
    assert result == date(2026, 5, 4)


def test_parse_iso_date_none_returns_none():
    assert _parse_iso_date(None) is None


def test_parse_iso_date_empty_string_returns_none():
    assert _parse_iso_date("") is None


def test_parse_iso_date_invalid_format_returns_none():
    assert _parse_iso_date("05/04/2026") is None
    assert _parse_iso_date("not-a-date") is None


# ---------------------------------------------------------------------------
# _parse_positive_int
# ---------------------------------------------------------------------------


def test_parse_positive_int_valid():
    assert _parse_positive_int(7, 21) == 7


def test_parse_positive_int_zero_uses_default():
    assert _parse_positive_int(0, 21) == 21


def test_parse_positive_int_negative_uses_default():
    assert _parse_positive_int(-5, 21) == 21


def test_parse_positive_int_string_value():
    assert _parse_positive_int("10", 21) == 10


def test_parse_positive_int_non_numeric_uses_default():
    assert _parse_positive_int("abc", 21) == 21


# ---------------------------------------------------------------------------
# _parse_non_negative_int
# ---------------------------------------------------------------------------


def test_parse_non_negative_int_zero_is_allowed():
    assert _parse_non_negative_int(0, 5) == 0


def test_parse_non_negative_int_positive_value():
    assert _parse_non_negative_int(3, 5) == 3


def test_parse_non_negative_int_negative_uses_default():
    assert _parse_non_negative_int(-1, 5) == 5


# ---------------------------------------------------------------------------
# _parse_bool
# ---------------------------------------------------------------------------


def test_parse_bool_true_values():
    for v in (True, 1, "true", "yes", "1", "on"):
        assert _parse_bool(v, False) is True, f"expected True for {v!r}"


def test_parse_bool_false_values():
    for v in (False, 0, "false", "no", "0", "off", ""):
        assert _parse_bool(v, True) is False, f"expected False for {v!r}"


def test_parse_bool_unrecognized_uses_default():
    assert _parse_bool("maybe", True) is True
    assert _parse_bool("maybe", False) is False


# ---------------------------------------------------------------------------
# _sanitize_drive_ids
# ---------------------------------------------------------------------------


def test_sanitize_drive_ids_filters_invalid():
    assert _sanitize_drive_ids([1, 2, "abc", -1, 0, None]) == [1, 2]


def test_sanitize_drive_ids_deduplicates():
    assert _sanitize_drive_ids([3, 3, 1]) == [3, 1]


def test_sanitize_drive_ids_non_list_returns_empty():
    assert _sanitize_drive_ids(None) == []
    assert _sanitize_drive_ids("1,2") == []


# ---------------------------------------------------------------------------
# _sanitize_monitor_config
# ---------------------------------------------------------------------------


def test_sanitize_monitor_config_returns_defaults_for_empty_dict():
    result = _sanitize_monitor_config({})
    defaults = MakerMonitorConfig()
    assert result.lookahead_days == defaults.lookahead_days
    assert result.enable_discovery == defaults.enable_discovery
    assert result.drive_ids == []


def test_sanitize_monitor_config_applies_valid_values():
    result = _sanitize_monitor_config({
        "lookahead_days": 14,
        "enable_discovery": False,
        "drive_ids": [1, 2],
        "tmdb_api_key": "  mykey  ",
    })
    assert result.lookahead_days == 14
    assert result.enable_discovery is False
    assert result.drive_ids == [1, 2]
    assert result.tmdb_api_key == "mykey"


def test_sanitize_monitor_config_clamps_invalid_ints_to_defaults():
    defaults = MakerMonitorConfig()
    result = _sanitize_monitor_config({"lookahead_days": -99, "discovery_max_results": 0})
    assert result.lookahead_days == defaults.lookahead_days
    assert result.discovery_max_results == defaults.discovery_max_results


def test_sanitize_monitor_config_deduplicates_languages():
    result = _sanitize_monitor_config({"discovery_languages": ["en", "EN", "ja", "en"]})
    assert result.discovery_languages == ["en", "ja"]


def test_sanitize_monitor_config_non_dict_returns_defaults():
    result = _sanitize_monitor_config("not a dict")
    assert result == MakerMonitorConfig()


def test_get_maker_monitor_config_returns_defaults_when_no_setting(client):
    response = client.get("/api/maker-tools/monitor/config")
    assert response.status_code == 200
    data = response.json()
    assert data["lookahead_days"] == MakerMonitorConfig().lookahead_days
    assert data["drive_ids"] == []


DEFAULT_CONFIG_ANSWER = {
    "tmdb_api_key": "", "lookahead_days": 21, "drive_ids": [], "enable_discovery": True, "discovery_popularity": 1.0,
    "discovery_vote_count": 0, "discovery_max_results": 25, "discovery_languages": ["en", "ko", "ja", "zh", "es"], "missing_retention_days": 2,
}


def test_the_monitor_config_is_answered_with_these_fields_and_no_others(client):
    assert client.get("/api/maker-tools/monitor/config").json() == DEFAULT_CONFIG_ANSWER

    saved = client.post("/api/maker-tools/monitor/config", json={"lookahead_days": 9, "drive_ids": [4, 2], "discovery_languages": ["FR"]})

    changed = {**DEFAULT_CONFIG_ANSWER, "lookahead_days": 9, "drive_ids": [4, 2], "discovery_languages": ["fr"]}
    assert (saved.status_code, saved.json()) == (200, changed)
    assert client.get("/api/maker-tools/monitor/config").json() == changed


def test_get_maker_monitor_config_returns_saved_config(client, test_db):
    config = MakerMonitorConfig(lookahead_days=14, drive_ids=[1, 2])
    test_db.add(Setting(key="maker_tools_monitor_config", value=config.model_dump_json()))
    test_db.commit()

    response = client.get("/api/maker-tools/monitor/config")
    assert response.status_code == 200
    data = response.json()
    assert data["lookahead_days"] == 14
    assert data["drive_ids"] == [1, 2]


# ---------------------------------------------------------------------------
# API: GET /api/maker-tools/monitor/last-result
# ---------------------------------------------------------------------------


def test_get_maker_monitor_last_result_returns_nothing_when_no_setting(client):
    response = client.get("/api/maker-tools/monitor/last-result")
    assert response.status_code == 200
    assert response.json() is None


def _saved_result():
    """A last result as a run saves it: every field of every model, none left at its default."""
    show = {
        "tmdb_id": "10", "name": "Soon", "homepage": "https://www.themoviedb.org/tv/10", "season_number": 2, "date": "2026-07-03",
        "first_air_year": "2024", "poster_exists": False, "poster_url": "https://image.tmdb.org/t/p/w342/soon.jpg", "overview": "Back soon.",
        "imdb_id": "tt0000010", "tvdb_id": 1010, "external_sources": ["Plex: TV Shows"], "date_source": "tvdb",
    }
    done = {**show, "tmdb_id": "30", "name": "Done", "season_number": 1, "date": "2026-07-10", "poster_exists": True, "date_source": "tmdb"}
    status = {"type": "CL2K", "have": True, "have_sources": ["My Drive"], "synced": True, "synced_sources": ["CL Drive"]}
    found = {
        "name": "New Show", "date": "2026-07-09", "popularity": 12.5, "overview": "Brand new.", "type": "Series",
        "homepage": "https://www.themoviedb.org/tv/77", "language": "en", "poster_url": "https://image.tmdb.org/t/p/w342/new.jpg",
        "imdb_id": "tt0000077", "tvdb_id": 7070, "statuses": [status],
    }
    return {
        "lookahead_days": 21, "range_start": "2026-07-01", "range_end": "2026-07-22", "total_scanned": 40, "total_premieres": 2, "total_needed": 1,
        "libraries": [{"library_name": "My Drive", "library_type": "CL2K", "total_scanned": 40, "premieres_found": 2, "posters_needed": 1, "shows": [show, done]}],
        "discovery": {"shows": [found], "movies": [{**found, "name": "New Movie", "type": "Movie", "tvdb_id": 8080}]},
    }


def test_the_saved_result_used_here_has_every_field_a_run_saves_and_no_other():
    saved = _saved_result()

    assert MakerMonitorRunResponse.model_validate(saved).model_dump() == saved


def test_the_last_result_is_answered_whole_with_an_alert_on_the_premiere_still_waiting(client, test_db):
    test_db.add(Setting(key=SETTING_MAKER_MONITOR_LAST_RESULT, value=json.dumps(_saved_result())))
    test_db.commit()

    with patch("modules.maker_monitor._monitor_today_local", return_value=date(2026, 7, 1)):
        response = client.get("/api/maker-tools/monitor/last-result")

    expected = _saved_result()
    expected["libraries"][0]["shows"][0]["alert"] = {"state": "on", "remind_on": "", "remind_choices": [{"days": 1, "on": "2026-07-02"}]}
    expected["libraries"][0]["shows"][1]["alert"] = None
    assert (response.status_code, response.json()) == (200, expected)


def test_a_result_saved_before_a_field_existed_is_answered_with_that_field_empty(client, test_db):
    # The first release saved a premiere and a discovery title with these fields only
    saved = _saved_result()
    show = {key: saved["libraries"][0]["shows"][1][key] for key in ("tmdb_id", "name", "homepage", "season_number", "date", "poster_exists", "external_sources")}
    found = {key: saved["discovery"]["shows"][0][key] for key in ("name", "date", "popularity", "overview", "type", "homepage", "language", "statuses")}
    saved["libraries"][0]["shows"], saved["discovery"] = [show], {"shows": [found], "movies": []}
    test_db.add(Setting(key=SETTING_MAKER_MONITOR_LAST_RESULT, value=json.dumps(saved)))
    test_db.commit()

    answered = client.get("/api/maker-tools/monitor/last-result").json()

    assert answered["libraries"][0]["shows"] == [{**show, "first_air_year": "", "poster_url": "", "overview": "", "imdb_id": "", "tvdb_id": None, "date_source": "", "alert": None}]
    assert answered["discovery"]["shows"] == [{**found, "poster_url": "", "imdb_id": "", "tvdb_id": None}]


# ---------------------------------------------------------------------------
# API: GET /api/maker-tools/monitor/needed-count
# ---------------------------------------------------------------------------


def test_get_maker_monitor_needed_count_zero_when_no_setting(client):
    response = client.get("/api/maker-tools/monitor/needed-count")
    assert response.status_code == 200
    assert response.json() == {"count": 0}


def test_get_maker_monitor_needed_count_returns_total_needed(client, test_db):
    payload = {"range_start": "2026-05-01", "total_needed": 4}
    test_db.add(
        Setting(key="maker_tools_monitor_last_result", value=json.dumps(payload))
    )
    test_db.commit()

    response = client.get("/api/maker-tools/monitor/needed-count")
    assert response.status_code == 200
    assert response.json() == {"count": 4}


def test_get_maker_monitor_needed_count_zero_when_total_needed_missing(client, test_db):
    payload = {"range_start": "2026-05-01", "total_premieres": 3}
    test_db.add(
        Setting(key="maker_tools_monitor_last_result", value=json.dumps(payload))
    )
    test_db.commit()

    response = client.get("/api/maker-tools/monitor/needed-count")
    assert response.status_code == 200
    assert response.json() == {"count": 0}


# ---------------------------------------------------------------------------
# Alerts: a premiere with no poster can be dismissed or held for a later reminder
# ---------------------------------------------------------------------------


def _alert_result(test_db):
    """Two premieres waiting for a poster and one that has it; today is 2026-07-01 in these tests."""
    payload = _saved_result()
    soon, done = payload["libraries"][0]["shows"]
    payload["libraries"][0]["shows"] = [soon, {**soon, "tmdb_id": "20", "name": "Far", "season_number": 5, "date": "2026-07-20"}, done]
    payload["libraries"][0]["posters_needed"] = payload["total_needed"] = 2
    test_db.add(Setting(key=SETTING_MAKER_MONITOR_LAST_RESULT, value=json.dumps(payload)))
    test_db.commit()


def _change_alert(client, tmdb_id, season, action, remind_days=None, library="My Drive"):
    return client.post("/api/maker-tools/monitor/alert", json={
        "library_name": library, "library_type": "CL2K", "tmdb_id": tmdb_id,
        "season_number": season, "action": action, "remind_days": remind_days,
    })


def _alerts_on(client, today):
    """Each show's alert in the last result, and the badge count, as read on the given day."""
    with patch("modules.maker_monitor._monitor_today_local", return_value=today):
        shows = client.get("/api/maker-tools/monitor/last-result").json()["libraries"][0]["shows"]
        count = client.get("/api/maker-tools/monitor/needed-count").json()["count"]
    return {show["name"]: show.get("alert") for show in shows}, count


def test_the_last_result_gives_each_needed_premiere_its_alert_and_reminder_choices(client, test_db):
    _alert_result(test_db)

    alerts, count = _alerts_on(client, date(2026, 7, 1))

    assert count == 2
    assert alerts["Done"] is None
    # Two days out: only the day before is still ahead
    assert alerts["Soon"] == {"state": "on", "remind_on": "", "remind_choices": [{"days": 1, "on": "2026-07-02"}]}
    assert alerts["Far"]["remind_choices"] == [
        {"days": 7, "on": "2026-07-13"}, {"days": 3, "on": "2026-07-17"}, {"days": 1, "on": "2026-07-19"},
    ]


def test_a_dismissed_premiere_leaves_the_count_until_it_is_restored(client, test_db):
    _alert_result(test_db)
    today = date(2026, 7, 1)

    with patch("modules.maker_monitor._monitor_today_local", return_value=today):
        dismissed = _change_alert(client, "20", 5, "dismiss")
    assert (dismissed.status_code, dismissed.json()["state"]) == (200, "dismissed")
    alerts, count = _alerts_on(client, today)
    assert (alerts["Far"]["state"], alerts["Soon"]["state"], count) == ("dismissed", "on", 1)
    # Still dismissed on the premiere day itself
    assert _alerts_on(client, date(2026, 7, 20))[1] == 1

    with patch("modules.maker_monitor._monitor_today_local", return_value=today):
        restored = _change_alert(client, "20", 5, "restore")
    assert restored.json()["state"] == "on"
    assert _alerts_on(client, today)[1] == 2
    assert json.loads(test_db.query(Setting).filter(Setting.key == SETTING_MAKER_MONITOR_QUIET).one().value) == {}


def test_remind_later_holds_a_premiere_until_its_reminder_day(client, test_db):
    _alert_result(test_db)

    with patch("modules.maker_monitor._monitor_today_local", return_value=date(2026, 7, 1)):
        held = _change_alert(client, "20", 5, "later", remind_days=7)
    assert held.json() == {
        "state": "later", "remind_on": "2026-07-13",
        "remind_choices": [{"days": 7, "on": "2026-07-13"}, {"days": 3, "on": "2026-07-17"}, {"days": 1, "on": "2026-07-19"}],
    }

    assert _alerts_on(client, date(2026, 7, 12))[1] == 1
    alerts, count = _alerts_on(client, date(2026, 7, 13))
    assert (alerts["Far"]["state"], count) == ("on", 2)


def test_a_reminder_follows_the_premiere_when_its_date_moves(client, test_db):
    _alert_result(test_db)
    with patch("modules.maker_monitor._monitor_today_local", return_value=date(2026, 7, 1)):
        _change_alert(client, "20", 5, "later", remind_days=7)

    saved = test_db.query(Setting).filter(Setting.key == SETTING_MAKER_MONITOR_LAST_RESULT).one()
    moved = json.loads(saved.value)
    moved["libraries"][0]["shows"][1]["date"] = "2026-07-30"
    saved.value = json.dumps(moved)
    test_db.commit()

    alerts, count = _alerts_on(client, date(2026, 7, 14))
    assert (alerts["Far"]["state"], alerts["Far"]["remind_on"], count) == ("later", "2026-07-23", 1)


def test_two_alert_changes_made_at_once_are_both_kept(test_db, monkeypatch):
    _alert_result(test_db)
    read, go = threading.Event(), threading.Event()
    read_quiet = maker_monitor._get_monitor_quiet

    def held_after_the_first_read(db):
        quiet = read_quiet(db)
        if not read.is_set():
            read.set()
            go.wait(5)
        return quiet

    monkeypatch.setattr(maker_monitor, "_get_monitor_quiet", held_after_the_first_read)

    def dismiss(tmdb_id, season):
        maker_monitor.set_monitor_alert(test_db, library_name="My Drive", library_type="CL2K", tmdb_id=tmdb_id, season_number=season, action="dismiss")

    first = threading.Thread(target=dismiss, args=("10", 2))
    first.start()
    assert read.wait(5)
    second = threading.Thread(target=dismiss, args=("20", 5))
    second.start()
    second.join(0.3)  # it waits for the first change to be saved
    go.set()
    first.join(5)
    second.join(5)

    kept = json.loads(test_db.query(Setting).filter(Setting.key == SETTING_MAKER_MONITOR_QUIET).one().value)
    assert sorted(json.loads(key)[2] for key in kept) == ["10", "20"]


def test_an_alert_is_kept_per_drive(client, test_db):
    _alert_result(test_db)
    saved = test_db.query(Setting).filter(Setting.key == SETTING_MAKER_MONITOR_LAST_RESULT).one()
    result = json.loads(saved.value)
    result["libraries"].append({**result["libraries"][0], "library_name": "Other Drive", "shows": [dict(result["libraries"][0]["shows"][1])]})
    result["total_needed"] = 3
    saved.value = json.dumps(result)
    test_db.commit()

    with patch("modules.maker_monitor._monitor_today_local", return_value=date(2026, 7, 1)):
        _change_alert(client, "20", 5, "dismiss")
        shows = [lib["shows"] for lib in client.get("/api/maker-tools/monitor/last-result").json()["libraries"]]
        count = client.get("/api/maker-tools/monitor/needed-count").json()["count"]

    assert (shows[0][1]["alert"]["state"], shows[1][0]["alert"]["state"], count) == ("dismissed", "on", 2)


def test_alert_changes_that_cannot_be_made_are_refused(client, test_db):
    _alert_result(test_db)
    with patch("modules.maker_monitor._monitor_today_local", return_value=date(2026, 7, 1)):
        passed = _change_alert(client, "10", 2, "later", remind_days=3)
        no_days = _change_alert(client, "20", 5, "later")
        has_poster = _change_alert(client, "30", 1, "dismiss")
        unknown = _change_alert(client, "20", 5, "dismiss", library="Not Mine")
        bad_action = _change_alert(client, "20", 5, "hide")

    assert (passed.status_code, passed.json()["detail"]) == (400, "That reminder day has already passed")
    assert (no_days.status_code, no_days.json()["detail"]) == (400, "Pick how many days before the premiere to be reminded")
    assert (has_poster.status_code, unknown.status_code, bad_action.status_code) == (404, 404, 422)
    assert test_db.query(Setting).filter(Setting.key == SETTING_MAKER_MONITOR_QUIET).first() is None


def test_a_quieted_premiere_is_forgotten_a_month_after_it_left_the_results(client, test_db):
    _alert_result(test_db)
    key_of = maker_monitor._quiet_key
    test_db.add(Setting(key=SETTING_MAKER_MONITOR_QUIET, value=json.dumps({
        key_of("My Drive", "CL2K", "77", 1): {"remind_days": None, "date": "2026-05-20"},
        key_of("My Drive", "CL2K", "88", 1): {"remind_days": None, "date": "2026-06-20"},
    })))
    test_db.commit()

    with patch("modules.maker_monitor._monitor_today_local", return_value=date(2026, 7, 1)):
        _change_alert(client, "20", 5, "dismiss")

    kept = json.loads(test_db.query(Setting).filter(Setting.key == SETTING_MAKER_MONITOR_QUIET).one().value)
    assert set(kept) == {key_of("My Drive", "CL2K", "88", 1), key_of("My Drive", "CL2K", "20", 5)}


def _summary_sent(test_db, today):
    """The summary message a finished scan of the alert fixture's three premieres sends on the given day."""
    shows = [
        MakerMonitorShowResult(tmdb_id="10", name="Soon", homepage="h/10", season_number=2, date="2026-07-03", poster_exists=False),
        MakerMonitorShowResult(tmdb_id="20", name="Far", homepage="h/20", season_number=5, date="2026-07-20", poster_exists=False),
        MakerMonitorShowResult(tmdb_id="30", name="Done", homepage="h/30", season_number=1, date="2026-07-10", poster_exists=True),
    ]
    response = MakerMonitorRunResponse(
        lookahead_days=21, range_start="2026-07-01", range_end="2026-07-22", total_scanned=9, total_premieres=3, total_needed=2,
        libraries=[MakerMonitorLibraryResult(library_name="My Drive", library_type="CL2K", total_scanned=9, premieres_found=3, posters_needed=2, shows=shows)],
    )
    with patch("modules.maker_monitor.send_notification") as send, \
         patch("modules.maker_monitor._monitor_today_local", return_value=today):
        maker_monitor._send_monitor_summary_notification(test_db, response, MakerMonitorConfig(), [])
    sent = send.call_args.kwargs
    return sent["description"], [field["value"] for field in sent["fields"]], sent["color"]


def test_the_summary_lists_every_premiere_while_none_is_quieted(test_db):
    description, counts, color = _summary_sent(test_db, date(2026, 7, 1))

    assert all(f"[{name}]" in description for name in ("Soon", "Far", "Done"))
    assert (counts, color) == (["3 Found", "2 Needed"], 16750592)


def test_the_summary_leaves_out_a_dismissed_premiere(client, test_db):
    _alert_result(test_db)
    with patch("modules.maker_monitor._monitor_today_local", return_value=date(2026, 7, 1)):
        _change_alert(client, "20", 5, "dismiss")

    description, counts, _ = _summary_sent(test_db, date(2026, 7, 1))

    assert "[Far]" not in description
    assert "[Soon]" in description and "[Done]" in description
    assert counts == ["2 Found", "1 Needed"]


def test_the_summary_brings_a_held_premiere_back_on_its_reminder_day(client, test_db):
    _alert_result(test_db)
    with patch("modules.maker_monitor._monitor_today_local", return_value=date(2026, 7, 1)):
        _change_alert(client, "20", 5, "later", remind_days=7)

    before, counts_before, _ = _summary_sent(test_db, date(2026, 7, 12))
    after, counts_after, _ = _summary_sent(test_db, date(2026, 7, 13))

    assert ("[Far]" in before, counts_before) == (False, ["2 Found", "1 Needed"])
    assert ("[Far]" in after, counts_after) == (True, ["3 Found", "2 Needed"])


def test_the_summary_turns_green_once_every_needed_premiere_is_quieted(client, test_db):
    _alert_result(test_db)
    with patch("modules.maker_monitor._monitor_today_local", return_value=date(2026, 7, 1)):
        _change_alert(client, "10", 2, "dismiss")
        _change_alert(client, "20", 5, "dismiss")

    description, counts, color = _summary_sent(test_db, date(2026, 7, 1))

    assert "[Done]" in description
    assert (counts, color) == (["1 Found", "0 Needed"], 5025616)


def test_a_broken_quiet_list_counts_every_needed_premiere(client, test_db):
    _alert_result(test_db)
    test_db.add(Setting(key=SETTING_MAKER_MONITOR_QUIET, value="not json"))
    test_db.commit()

    assert _alerts_on(client, date(2026, 7, 1))[1] == 2


# ---------------------------------------------------------------------------
# API: POST /api/maker-tools/monitor/config
# ---------------------------------------------------------------------------


def test_save_maker_monitor_config_persists_and_returns_config(client):
    payload = {"lookahead_days": 30, "drive_ids": [], "enable_discovery": False}
    response = client.post("/api/maker-tools/monitor/config", json=payload)
    assert response.status_code == 200
    data = response.json()
    assert data["lookahead_days"] == 30
    assert data["enable_discovery"] is False


def test_save_maker_monitor_config_promotes_tmdb_key_to_global_setting(client, test_db):
    payload = {"tmdb_api_key": "supersecretkey", "drive_ids": []}
    response = client.post("/api/maker-tools/monitor/config", json=payload)
    assert response.status_code == 200
    # tmdb_api_key should be cleared from the returned config (stored globally)
    assert response.json()["tmdb_api_key"] == ""

    # The global setting should now exist
    setting = test_db.query(Setting).filter(Setting.key == "tmdb_api_key").first()
    assert setting is not None
    assert setting.value == "supersecretkey"


# ---------------------------------------------------------------------------
# API: POST /api/maker-tools/monitor/run
# ---------------------------------------------------------------------------


def test_run_maker_monitor_queues_job_and_returns_job_id(client):
    with patch("api.maker_monitor.job_queue") as mock_queue:
        mock_queue.submit = MagicMock()
        response = client.post("/api/maker-tools/monitor/run", json={})

    assert response.status_code == 200
    data = response.json()
    assert "job_id" in data
    assert isinstance(data["job_id"], int)
    assert "queued" in data["message"].lower() or "monitor" in data["message"].lower()
    mock_queue.submit.assert_called_once()


def test_a_run_started_from_the_page_queues_the_job_with_what_was_asked(client):
    with patch("api.maker_monitor.job_queue") as queue:
        response = client.post("/api/maker-tools/monitor/run", json={"config": {"drive_ids": [4], "lookahead_days": 9}, "save_config": True})

    (job_func, job_id, same_id, config, save_config, notify), _ = queue.submit.call_args
    assert response.json() == {"job_id": job_id, "message": "Maker Monitor queued in background. Monitor progress via Jobs."}
    assert job_id == same_id and job_func is maker_monitor.run_maker_monitor_background_job
    assert (config["drive_ids"], config["lookahead_days"], save_config, notify) == ([4], 9, True, True)


@pytest.mark.skipif(not hasattr(time, "tzset"), reason="requires POSIX time.tzset()")
def test_completed_monitor_job_stays_in_ws_recent_window():
    """A finished Maker Monitor job must record completed_at in UTC so it remains
    inside the job-WebSocket 'recently completed' window the sidebar relies on.

    Regression: storing local wall-clock time (datetime.now().astimezone()) put the
    completed_at hours behind the UTC cutoff for users behind UTC, so the completed
    job was filtered out of the broadcast and the Maker Tools badge never refreshed
    after a scan (it only updated on a full page reload).
    """
    from datetime import datetime, timedelta, timezone

    from database import SessionLocal
    from models.job import (
        JOB_STATUS_COMPLETED,
        JOB_STATUSES_RECENT_TERMINAL,
        JOB_TYPE_MAKER_MONITOR,
        Job,
        create_job,
    )

    # Force a timezone well behind UTC so local wall-clock differs from UTC; under
    # the old code this is exactly what pushed completed_at outside the window.
    original_tz = os.environ.get("TZ")
    os.environ["TZ"] = "America/New_York"
    time.tzset()

    session = SessionLocal()
    job_id = None
    try:
        job = create_job(session, JOB_TYPE_MAKER_MONITOR, "test monitor scan")
        job_id = job.id

        # Skip the real scan; we only care about how the job lifecycle stamps completed_at.
        with patch.object(maker_monitor, "run_maker_monitor_scan_internal", return_value=MagicMock()):
            maker_monitor.run_maker_monitor_background_job(job_id, {}, False, False)

        session.expire_all()
        completed = session.query(Job).filter(Job.id == job_id).one()
        assert completed.status == JOB_STATUS_COMPLETED

        # Replicate the exact filter the job WebSocket uses to choose which finished
        # jobs to broadcast (api/jobs.py): the job must still be visible right after it
        # completes, otherwise the sidebar never sees the completion event.
        two_minutes_ago = datetime.now(timezone.utc) - timedelta(minutes=2)
        visible = (
            session.query(Job)
            .filter(
                Job.id == job_id,
                Job.status.in_(JOB_STATUSES_RECENT_TERMINAL),
                Job.completed_at >= two_minutes_ago,
            )
            .first()
        )
        assert visible is not None, "completed maker_monitor job fell outside the WS recent window"
    finally:
        if job_id is not None:
            session.query(Job).filter(Job.id == job_id).delete()
            session.commit()
        session.close()
        if original_tz is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = original_tz
        time.tzset()


def test_a_monitor_job_that_cannot_run_ends_failed_with_the_reason():
    from database import SessionLocal
    from models.drive import Drive
    from models.job import JOB_STATUS_FAILED, JOB_TYPE_MAKER_MONITOR, Job, create_job

    cases = (  # the saved TMDB key, the drives asked for -> what the job row says
        ("", [], "TMDB API key is not configured. Add it in Settings → General → API Keys."),
        ("key", [], "At least one monitor drive is required"),
        ("key", [987654321], "No valid selected drives found"),
    )
    session = SessionLocal()
    job_ids = []
    try:
        assert session.query(Drive).filter(Drive.id == 987654321).first() is None
        for key, drive_ids, reason in cases:
            job_ids.append(create_job(session, JOB_TYPE_MAKER_MONITOR, "test monitor scan").id)
            with patch("services.tmdb.saved_key", return_value=key), pytest.raises(MonitorRefused):
                maker_monitor.run_maker_monitor_background_job(job_ids[-1], {"drive_ids": drive_ids}, False, False)

            session.expire_all()
            failed = session.query(Job).filter(Job.id == job_ids[-1]).one()
            assert (failed.status, failed.error, failed.progress) == (JOB_STATUS_FAILED, reason, 100)
            assert failed.completed_at is not None
    finally:
        session.query(Job).filter(Job.id.in_(job_ids)).delete(synchronize_session=False)
        session.commit()
        session.close()


def test_a_scheduled_run_queues_a_job_with_the_saved_settings(test_db):
    from models.job import JOB_TYPE_MAKER_MONITOR, Job

    test_db.add(Setting(key=SETTING_MAKER_MONITOR_CONFIG, value=json.dumps({"drive_ids": [3, 5], "lookahead_days": 30})))
    test_db.commit()

    with patch("modules.maker_monitor.job_queue") as queue:
        maker_monitor.run_maker_monitor_scan_for_schedule(test_db)

    (job_func, job_id, same_id, config, save_config, notify), _ = queue.submit.call_args
    job = test_db.query(Job).filter(Job.id == job_id).one()
    assert job_func is maker_monitor.run_maker_monitor_background_job and same_id == job_id
    assert (job.job_type, job.message) == (JOB_TYPE_MAKER_MONITOR, "Queued Maker Monitor scan (scheduled)")
    assert (config["drive_ids"], config["lookahead_days"], save_config, notify) == ([3, 5], 30, False, True)


def test_the_scheduler_runs_the_monitors_scheduled_run():
    import core.scheduler as scheduler

    assert scheduler.run_maker_monitor_scan_for_schedule is maker_monitor.run_maker_monitor_scan_for_schedule
    with patch.object(scheduler, "run_maker_monitor_scan_for_schedule") as run:
        scheduler.run_maker_monitor_for_schedule()

    run.assert_called_once()


# ---------------------------------------------------------------------------
# _translate_year_season / monitor year-numbered seasons (Shark Week)
# ---------------------------------------------------------------------------


def _tvdb_year_rows(*years):
    return [{"id": 1000 + i, "number": y, "name": "", "image": None, "year": str(y)}
            for i, y in enumerate(years)]


def test_translate_year_season_maps_by_air_year():
    with patch("services.tvdb.fetch_series_seasons",
               return_value=_tvdb_year_rows(0, 1988, 1989, 2025, 2026)):
        assert _translate_year_season(37, 2026, 81189, ("tvdb-key", "")) == 2026


def test_translate_year_season_falls_back_to_ordinal_position():
    """Premiere air year missing from TVDB's list: TMDB season k maps to the k-th aired season."""
    with patch("services.tvdb.fetch_series_seasons",
               return_value=_tvdb_year_rows(1988, 1989, 1990)):
        assert _translate_year_season(2, 2027, 81189, ("tvdb-key", "")) == 1989


def test_translate_year_season_leaves_sequential_shows_alone():
    with patch("services.tvdb.fetch_series_seasons",
               return_value=_tvdb_year_rows(0, 1, 2, 3)):
        assert _translate_year_season(4, 2026, 81189, ("tvdb-key", "")) is None


def test_translate_year_season_skips_without_tvdb_key():
    with patch("services.tvdb.fetch_series_seasons",
               side_effect=AssertionError("should not be called")):
        assert _translate_year_season(37, 2026, 81189, ("", "")) is None


def test_translate_year_season_survives_tvdb_error():
    import services.tvdb as tvdb_service
    with patch("services.tvdb.fetch_series_seasons",
               side_effect=tvdb_service.TvdbError("TheTVDB is down")):
        assert _translate_year_season(37, 2026, 81189, ("tvdb-key", "")) is None


def _shark_week_payload():
    return {
        "name": "Shark Week",
        "first_air_date": "1988-07-17",
        "poster_path": "/shark.jpg",
        "external_ids": {"imdb_id": "tt0000001", "tvdb_id": 81189},
        "next_episode_to_air": {"air_date": "2026-07-27", "season_number": 37, "episode_number": 1},
    }


def test_check_show_status_reads_the_shows_other_ids_in_the_one_request_for_the_show():
    with patch("services.tmdb.requests.get", return_value=_tmdb_resp(_shark_week_payload())) as get, \
         patch("modules.maker_monitor._monitor_today_local", return_value=date(2026, 7, 26)), \
         patch("services.tvdb.fetch_series_outline", return_value=None), \
         patch("services.tvdb.fetch_series_seasons", return_value=_tvdb_year_rows(1988, 1989, 2025, 2026)):
        result = _check_show_status("3959", {1988}, "tmdb-key", 21, ("tvdb-key", ""))

    assert get.call_count == 1
    assert get.call_args[0] == ("https://api.themoviedb.org/3/tv/3959",)
    assert get.call_args[1]["params"] == {"api_key": "tmdb-key", "language": "en-US", "append_to_response": "external_ids"}
    assert (result.imdb_id, result.tvdb_id) == ("tt0000001", 81189)


def test_check_show_status_reads_the_shows_other_ids_by_the_clients_rule():
    cases = [  # what TMDB adds as other ids -> the ids of the show; a show with no IMDb id is listed with an empty one
        ({"imdb_id": " tt0000001 ", "tvdb_id": "81189"}, ("tt0000001", 81189)),
        ({"imdb_id": None, "tvdb_id": 0}, ("", None)),
    ]
    for other_ids, read in cases:
        with patch("services.tmdb.requests.get", return_value=_tmdb_resp({**_shark_week_payload(), "external_ids": other_ids})), \
             patch("modules.maker_monitor._monitor_today_local", return_value=date(2026, 7, 26)), \
             patch("services.tvdb.fetch_series_outline", return_value=None), \
             patch("services.tvdb.fetch_series_seasons", return_value=_tvdb_year_rows(1988, 1989, 2025, 2026)):
            result = _check_show_status("3959", {1988}, "tmdb-key", 21, ("tvdb-key", ""))

        assert (result.imdb_id, result.tvdb_id) == read


def test_check_show_status_matches_year_numbered_drive_files():
    existing = {1988, 1989, 2025, 2026}
    with patch("services.maker_tmdb.fetch_json", return_value=_shark_week_payload()), \
         patch("modules.maker_monitor._monitor_today_local", return_value=date(2026, 7, 26)), \
         patch("services.tvdb.fetch_series_outline", return_value=None), \
         patch("services.tvdb.fetch_series_seasons",
               return_value=_tvdb_year_rows(1988, 1989, 2025, 2026)):
        result = _check_show_status("3959", existing, "tmdb-key", 21, ("tvdb-key", ""))

    assert result is not None
    assert result.season_number == 2026
    assert result.poster_exists is True


def test_check_show_status_reports_year_season_as_needed_when_missing():
    existing = {1988, 1989, 2025}
    with patch("services.maker_tmdb.fetch_json", return_value=_shark_week_payload()), \
         patch("modules.maker_monitor._monitor_today_local", return_value=date(2026, 7, 26)), \
         patch("services.tvdb.fetch_series_outline", return_value=None), \
         patch("services.tvdb.fetch_series_seasons",
               return_value=_tvdb_year_rows(1988, 1989, 2025, 2026)):
        result = _check_show_status("3959", existing, "tmdb-key", 21, ("tvdb-key", ""))

    assert result is not None
    assert result.season_number == 2026
    assert result.poster_exists is False


def test_check_show_status_keeps_tmdb_number_without_tvdb_key():
    with patch("services.maker_tmdb.fetch_json", return_value=_shark_week_payload()), \
         patch("modules.maker_monitor._monitor_today_local", return_value=date(2026, 7, 26)), \
         patch("services.tvdb.fetch_series_outline", side_effect=AssertionError("should not be called")), \
         patch("services.tvdb.fetch_series_seasons",
               side_effect=AssertionError("should not be called")):
        result = _check_show_status("3959", {1988, 1989}, "tmdb-key", 21)

    assert result is not None
    assert result.season_number == 37
    assert result.poster_exists is False


# ---------------------------------------------------------------------------
# _check_show_status: TheTVDB premiere lookup with TMDB fallback
# ---------------------------------------------------------------------------


def _tvdb_outline(*season_numbers, last_aired=None, next_aired=None):
    return {"season_numbers": sorted(season_numbers), "last_aired": last_aired, "next_aired": next_aired}


def _tvdb_episodes(*aired):
    return [{"number": i + 1, "aired": d} for i, d in enumerate(aired)]


def _monitor_payload(next_season=2, next_air_date="2026-07-27"):
    return {
        "name": "Some Show",
        "first_air_date": "2020-01-01",
        "poster_path": "/p.jpg",
        "external_ids": {"imdb_id": "tt1", "tvdb_id": 4242},
        "next_episode_to_air": {"air_date": next_air_date, "season_number": next_season, "episode_number": 1},
    }


def test_check_show_status_takes_the_premiere_from_tvdb():
    """TVDB's newest season decides, even when TMDB's next episode says a different season."""
    episodes = MagicMock(return_value=_tvdb_episodes("2026-08-01", "2026-08-08"))
    with patch("services.maker_tmdb.fetch_json", return_value=_monitor_payload(next_season=2)), \
         patch("modules.maker_monitor._monitor_today_local", return_value=date(2026, 7, 26)), \
         patch("services.tvdb.fetch_series_outline", return_value=_tvdb_outline(0, 1, 2, 3, next_aired="2026-08-01")), \
         patch("services.tvdb.fetch_season_episodes", episodes), \
         patch("services.tvdb.fetch_series_seasons", side_effect=AssertionError("no year translation on the TVDB path")):
        result = _check_show_status("1", {1, 2}, "tmdb-key", 21, ("tvdb-key", ""))

    assert result is not None
    assert (result.season_number, result.date, result.date_source) == (3, "2026-08-01", "tvdb")
    assert result.poster_exists is False
    assert episodes.call_args.kwargs["season_number"] == 3


def test_check_show_status_tvdb_catches_a_daily_show_mid_run():
    """General Hospital: the next episode is S64E03, but the season opened yesterday, inside the grace day."""
    with patch("services.maker_tmdb.fetch_json", return_value={**_monitor_payload(), "next_episode_to_air": None}), \
         patch("modules.maker_monitor._monitor_today_local", return_value=date(2026, 9, 9)), \
         patch("services.tvdb.fetch_series_outline",
               return_value=_tvdb_outline(63, 64, last_aired="2026-09-10", next_aired="2026-09-10")), \
         patch("services.tvdb.fetch_season_episodes",
               return_value=_tvdb_episodes("2026-09-08", "2026-09-09", "2026-09-10")):
        result = _check_show_status("1", {63}, "tmdb-key", 21, ("tvdb-key", ""))

    assert result is not None
    assert (result.season_number, result.date, result.poster_exists) == (64, "2026-09-08", False)


def test_check_show_status_tvdb_reports_an_existing_poster():
    with patch("services.maker_tmdb.fetch_json", return_value=_monitor_payload()), \
         patch("modules.maker_monitor._monitor_today_local", return_value=date(2026, 7, 26)), \
         patch("services.tvdb.fetch_series_outline", return_value=_tvdb_outline(1, 2, next_aired="2026-08-01")), \
         patch("services.tvdb.fetch_season_episodes", return_value=_tvdb_episodes("2026-08-01")):
        result = _check_show_status("1", {1, 2}, "tmdb-key", 21, ("tvdb-key", ""))

    assert result is not None
    assert (result.season_number, result.poster_exists) == (2, True)


def test_check_show_status_tvdb_steps_past_an_undated_placeholder_season():
    episodes = MagicMock(side_effect=[_tvdb_episodes(None), _tvdb_episodes("2026-08-01")])
    with patch("services.maker_tmdb.fetch_json", return_value=_monitor_payload()), \
         patch("modules.maker_monitor._monitor_today_local", return_value=date(2026, 7, 26)), \
         patch("services.tvdb.fetch_series_outline", return_value=_tvdb_outline(1, 2, 3, next_aired="2026-08-01")), \
         patch("services.tvdb.fetch_season_episodes", episodes):
        result = _check_show_status("1", {1}, "tmdb-key", 21, ("tvdb-key", ""))

    assert result is not None
    assert result.season_number == 2
    assert [c.kwargs["season_number"] for c in episodes.call_args_list] == [3, 2]


def test_check_show_status_tvdb_gives_up_after_the_probe_limit():
    episodes = MagicMock(return_value=_tvdb_episodes(None))
    with patch("services.maker_tmdb.fetch_json", return_value=_monitor_payload()), \
         patch("modules.maker_monitor._monitor_today_local", return_value=date(2026, 7, 26)), \
         patch("services.tvdb.fetch_series_outline", return_value=_tvdb_outline(1, 2, 3, 4, 5, next_aired="2026-08-01")), \
         patch("services.tvdb.fetch_season_episodes", episodes):
        assert _check_show_status("1", {1}, "tmdb-key", 21, ("tvdb-key", "")) is None

    assert [c.kwargs["season_number"] for c in episodes.call_args_list] == [5, 4, 3]


def test_check_show_status_tvdb_quiet_show_skips_the_season_lookup():
    """Nothing aired near the window: TVDB is trusted without a second call, and TMDB doesn't get a vote."""
    with patch("services.maker_tmdb.fetch_json", return_value=_monitor_payload()), \
         patch("modules.maker_monitor._monitor_today_local", return_value=date(2026, 7, 26)), \
         patch("services.tvdb.fetch_series_outline", return_value=_tvdb_outline(1, 2, last_aired="2025-12-01")), \
         patch("services.tvdb.fetch_season_episodes", side_effect=AssertionError("should not be called")):
        assert _check_show_status("1", {1}, "tmdb-key", 21, ("tvdb-key", "")) is None


def test_check_show_status_tvdb_mid_season_show_is_not_a_premiere():
    with patch("services.maker_tmdb.fetch_json", return_value=_monitor_payload()), \
         patch("modules.maker_monitor._monitor_today_local", return_value=date(2026, 7, 26)), \
         patch("services.tvdb.fetch_series_outline", return_value=_tvdb_outline(1, 2, next_aired="2026-08-01")), \
         patch("services.tvdb.fetch_season_episodes", return_value=_tvdb_episodes("2026-05-01", "2026-08-01")):
        assert _check_show_status("1", {1}, "tmdb-key", 21, ("tvdb-key", "")) is None


def test_check_show_status_falls_back_to_tmdb_when_tvdb_fails():
    import services.tvdb as tvdb_service
    with patch("services.maker_tmdb.fetch_json", return_value=_monitor_payload(next_season=2)), \
         patch("modules.maker_monitor._monitor_today_local", return_value=date(2026, 7, 26)), \
         patch("services.tvdb.fetch_series_outline", side_effect=tvdb_service.TvdbError("down")), \
         patch("services.tvdb.fetch_series_seasons", side_effect=tvdb_service.TvdbError("down")):
        result = _check_show_status("1", {1}, "tmdb-key", 21, ("tvdb-key", ""))

    assert result is not None
    assert (result.season_number, result.date, result.date_source) == (2, "2026-07-27", "tmdb")


def test_check_show_status_falls_back_to_tmdb_when_tvdb_lists_no_seasons():
    with patch("services.maker_tmdb.fetch_json", return_value=_monitor_payload(next_season=2)), \
         patch("modules.maker_monitor._monitor_today_local", return_value=date(2026, 7, 26)), \
         patch("services.tvdb.fetch_series_outline", return_value=_tvdb_outline(0, next_aired="2026-08-01")), \
         patch("services.tvdb.fetch_season_episodes", side_effect=AssertionError("should not be called")), \
         patch("services.tvdb.fetch_series_seasons", return_value=[]):
        result = _check_show_status("1", {1}, "tmdb-key", 21, ("tvdb-key", ""))

    assert result is not None
    assert (result.season_number, result.date_source) == (2, "tmdb")


def test_check_show_status_uses_tmdb_when_the_show_has_no_tvdb_id():
    payload = _monitor_payload(next_season=2)
    payload["external_ids"] = {"imdb_id": "tt1", "tvdb_id": None}
    with patch("services.maker_tmdb.fetch_json", return_value=payload), \
         patch("modules.maker_monitor._monitor_today_local", return_value=date(2026, 7, 26)), \
         patch("services.tvdb.fetch_series_outline", side_effect=AssertionError("should not be called")):
        result = _check_show_status("1", {1}, "tmdb-key", 21, ("tvdb-key", ""))

    assert result is not None
    assert (result.season_number, result.date_source) == (2, "tmdb")


def test_check_show_status_quiet_show_with_a_drive_tag_never_calls_tmdb():
    tally = SourceTally()
    with patch("services.maker_tmdb.fetch_json", side_effect=AssertionError("TMDB must not be called")), \
         patch("modules.maker_monitor._monitor_today_local", return_value=date(2026, 7, 26)), \
         patch("services.tvdb.fetch_series_outline", return_value=_tvdb_outline(1, 2, last_aired="2025-12-01")) as outline:
        assert _check_show_status("1", {1}, "tmdb-key", 21, ("tvdb-key", ""), tally, tvdb_id=4242) is None

    assert outline.call_args.kwargs["tvdb_id"] == 4242
    assert tally.counts == {"tvdb": 1, "tmdb": 0, "skipped_ended": 0}


def test_check_show_status_premiere_with_a_drive_tag_fetches_tmdb_once_for_the_card():
    fetch = MagicMock(return_value=_monitor_payload())
    with patch("services.maker_tmdb.fetch_json", fetch), \
         patch("modules.maker_monitor._monitor_today_local", return_value=date(2026, 7, 26)), \
         patch("services.tvdb.fetch_series_outline", return_value=_tvdb_outline(1, 2, next_aired="2026-08-01")) as outline, \
         patch("services.tvdb.fetch_season_episodes", return_value=_tvdb_episodes("2026-08-01")):
        result = _check_show_status("1", {1}, "tmdb-key", 21, ("tvdb-key", ""), tvdb_id=4242)

    assert result is not None
    assert (result.name, result.season_number, result.date_source, result.tvdb_id) == ("Some Show", 2, "tvdb", 4242)
    assert fetch.call_count == 1
    assert outline.call_count == 1


def test_check_show_status_tries_tmdbs_tvdb_id_when_the_drive_tag_is_unknown_to_tvdb():
    """A stale drive tag TVDB has no record of: TMDB's own tvdb id gets one try before TMDB decides."""
    outline = MagicMock(side_effect=lambda *, tvdb_id, api_key, pin:
                        _tvdb_outline(1, 2, next_aired="2026-08-01") if tvdb_id == 4242 else None)
    with patch("services.maker_tmdb.fetch_json", return_value=_monitor_payload()), \
         patch("modules.maker_monitor._monitor_today_local", return_value=date(2026, 7, 26)), \
         patch("services.tvdb.fetch_series_outline", outline), \
         patch("services.tvdb.fetch_season_episodes", return_value=_tvdb_episodes("2026-08-01")):
        result = _check_show_status("1", {1}, "tmdb-key", 21, ("tvdb-key", ""), tvdb_id=9999)

    assert result is not None
    assert (result.season_number, result.date_source, result.tvdb_id) == (2, "tvdb", 4242)
    assert [c.kwargs["tvdb_id"] for c in outline.call_args_list] == [9999, 4242]


def test_check_show_status_does_not_retry_the_same_tvdb_id_after_a_failure():
    import services.tvdb as tvdb_service
    outline = MagicMock(side_effect=tvdb_service.TvdbError("down"))
    with patch("services.maker_tmdb.fetch_json", return_value=_monitor_payload(next_season=2)), \
         patch("modules.maker_monitor._monitor_today_local", return_value=date(2026, 7, 26)), \
         patch("services.tvdb.fetch_series_outline", outline), \
         patch("services.tvdb.fetch_series_seasons", side_effect=tvdb_service.TvdbError("down")):
        result = _check_show_status("1", {1}, "tmdb-key", 21, ("tvdb-key", ""), tvdb_id=4242)

    assert result is not None
    assert (result.season_number, result.date_source) == (2, "tmdb")
    assert outline.call_count == 1


def test_scan_library_captures_the_drive_tvdb_tag_per_show(tmp_path):
    (tmp_path / "Show (2020) {tmdb-1} {tvdb-4242} - Season 1.jpg").write_bytes(b"x")
    (tmp_path / "Show (2020) {tmdb-1} {tvdb-4242} - Season 2.jpg").write_bytes(b"x")
    (tmp_path / "Untagged (2021) {tmdb-3} - Season 1.jpg").write_bytes(b"x")
    (tmp_path / "Movie (2019) {tmdb-2}.jpg").write_bytes(b"x")

    tv, movies, tvdb_ids = _scan_library(str(tmp_path), "lib")

    assert tv == {"1": {1, 2}, "3": {1}}
    assert movies == {"2"}
    assert tvdb_ids == {"1": 4242}


# ---------------------------------------------------------------------------
# StatusCache: ended shows skip their premiere check until a rolling re-check
# ---------------------------------------------------------------------------


def _cached(status, next_aired=None, recheck="2026-08-03"):
    return {"status": status, "next_aired": next_aired, "checked": "2026-07-20", "recheck": recheck}


def test_status_cache_skips_an_ended_show_until_its_recheck_date():
    cache = StatusCache()
    today = date(2026, 9, 9)
    cache.record("tvdb", 1, "Ended", None, today)
    recheck = date.fromisoformat(cache.dump()["tvdb:1"]["recheck"])
    assert today < recheck <= today + timedelta(days=MAKER_MONITOR_ENDED_RECHECK_DAYS)
    assert cache.skip("tvdb", 1, recheck - timedelta(days=1)) is True
    assert cache.skip("tvdb", 1, recheck) is False


def test_status_cache_recheck_of_a_known_show_gets_the_full_window():
    cache = StatusCache({"tvdb:1": _cached("Ended")})
    cache.record("tvdb", 1, "Ended", None, date(2026, 9, 9))
    assert cache.dump()["tvdb:1"]["recheck"] == (date(2026, 9, 9) + timedelta(days=MAKER_MONITOR_ENDED_RECHECK_DAYS)).isoformat()


def test_status_cache_never_skips_continuing_dated_or_unknown_shows():
    cache = StatusCache({
        "tvdb:1": _cached("Continuing"),
        "tvdb:2": _cached("Ended", next_aired="2026-10-01"),
        "tvdb:3": _cached("Upcoming"),
        "tmdb:4": _cached("Canceled"),
    })
    today = date(2026, 7, 26)
    assert cache.skip("tvdb", 1, today) is False
    assert cache.skip("tvdb", 2, today) is False
    assert cache.skip("tvdb", 3, today) is False
    assert cache.skip("tvdb", 9, today) is False
    assert cache.skip("tvdb", None, today) is False
    assert cache.skip("tmdb", 4, today) is True


def test_status_cache_first_sightings_spread_across_the_window():
    cache = StatusCache()
    for i in range(500):
        cache.record("tvdb", i + 1, "Ended", None, date(2026, 9, 9))
    assert len({entry["recheck"] for entry in cache.dump().values()}) == MAKER_MONITOR_ENDED_RECHECK_DAYS


def test_status_cache_ignores_a_record_without_a_status():
    cache = StatusCache()
    cache.record("tvdb", 1, None, None, date(2026, 9, 9))
    cache.record("tvdb", None, "Ended", None, date(2026, 9, 9))
    assert cache.dump() == {}


def test_status_cache_prune_keeps_only_shows_this_run_touched():
    cache = StatusCache({"tvdb:1": _cached("Ended"), "tvdb:2": _cached("Ended"), "tvdb:3": _cached("Continuing")})
    today = date(2026, 7, 26)
    assert cache.skip("tvdb", 1, today) is True
    cache.record("tvdb", 3, "Continuing", None, today)
    cache.prune()
    assert set(cache.dump()) == {"tvdb:1", "tvdb:3"}


def test_status_cache_describe_counts_ended_entries():
    cache = StatusCache({"tvdb:1": _cached("Ended"), "tmdb:2": _cached("Canceled"), "tvdb:3": _cached("Continuing")})
    assert cache.describe() == "ended=2 of 3 cached"


def test_status_cache_round_trips_through_the_setting(test_db):
    from models.setting import upsert_setting
    cache = StatusCache()
    cache.record("tvdb", 1, "Ended", None, date(2026, 9, 9))
    upsert_setting(test_db, SETTING_MAKER_MONITOR_STATUS_CACHE, json.dumps(cache.dump()))
    test_db.commit()
    assert StatusCache.load(test_db).dump() == cache.dump()


def test_status_cache_load_starts_fresh_from_a_broken_setting(test_db):
    from models.setting import upsert_setting
    upsert_setting(test_db, SETTING_MAKER_MONITOR_STATUS_CACHE, "not json")
    test_db.commit()
    assert StatusCache.load(test_db).dump() == {}


def test_status_cache_lookback_is_the_last_check_of_a_skippable_show():
    cache = StatusCache({
        "tvdb:1": _cached("Ended"),
        "tvdb:2": _cached("Continuing"),
        "tvdb:3": _cached("Ended", next_aired="2026-10-01"),
    })
    assert cache.lookback("tvdb", 1) == date(2026, 7, 20)
    assert cache.lookback("tvdb", 2) is None
    assert cache.lookback("tvdb", 3) is None
    assert cache.lookback("tvdb", 9) is None
    assert cache.lookback("tvdb", None) is None


def test_check_show_status_recheck_catches_a_revival_that_premiered_while_skipped():
    """Cached Ended on Jul 20 and due again: TVDB now lists a season that opened Aug 1, before yesterday."""
    cache = StatusCache({"tvdb:4242": _cached("Ended", recheck="2026-08-10")})
    outline = {**_tvdb_outline(1, 2, last_aired="2026-08-08", next_aired="2026-08-15"), "status": "Continuing"}
    with patch("services.maker_tmdb.fetch_json", return_value=_monitor_payload()), \
         patch("modules.maker_monitor._monitor_today_local", return_value=date(2026, 8, 10)), \
         patch("services.tvdb.fetch_series_outline", return_value=outline), \
         patch("services.tvdb.fetch_season_episodes", return_value=_tvdb_episodes("2026-08-01", "2026-08-08", "2026-08-15")):
        result = _check_show_status("1", {1}, "tmdb-key", 21, ("tvdb-key", ""), tvdb_id=4242, status_cache=cache)

    assert result is not None
    assert (result.season_number, result.date, result.date_source) == (2, "2026-08-01", "tvdb")
    assert cache.dump()["tvdb:4242"]["status"] == "Continuing"


def test_check_show_status_lookback_does_not_widen_a_daily_check():
    """A show cached Continuing is checked daily, so a premiere older than the grace day stays out."""
    cache = StatusCache({"tvdb:4242": _cached("Continuing")})
    with patch("services.maker_tmdb.fetch_json", return_value=_monitor_payload()), \
         patch("modules.maker_monitor._monitor_today_local", return_value=date(2026, 8, 10)), \
         patch("services.tvdb.fetch_series_outline", return_value=_tvdb_outline(1, 2, next_aired="2026-08-15")), \
         patch("services.tvdb.fetch_season_episodes", return_value=_tvdb_episodes("2026-08-01", "2026-08-15")):
        assert _check_show_status("1", {1}, "tmdb-key", 21, ("tvdb-key", ""), tvdb_id=4242, status_cache=cache) is None


def test_check_show_status_tmdb_recheck_uses_the_last_aired_episode():
    """Without a TVDB key the look-back needs TMDB's last episode, since a past premiere is no longer 'next'."""
    cache = StatusCache({"tmdb:1": _cached("Canceled", recheck="2026-08-10")})
    payload = {
        **_monitor_payload(), "status": "Returning Series",
        "next_episode_to_air": {"air_date": "2026-08-15", "season_number": 2, "episode_number": 3},
        "last_episode_to_air": {"air_date": "2026-08-01", "season_number": 2, "episode_number": 1},
    }
    with patch("services.maker_tmdb.fetch_json", return_value=payload), \
         patch("modules.maker_monitor._monitor_today_local", return_value=date(2026, 8, 10)):
        result = _check_show_status("1", {1}, "tmdb-key", 21, status_cache=cache)

    assert result is not None
    assert (result.season_number, result.date, result.date_source) == (2, "2026-08-01", "tmdb")


def test_check_show_status_skips_a_cached_ended_show_without_any_call():
    cache = StatusCache({"tvdb:4242": _cached("Ended")})
    tally = SourceTally()
    with patch("services.maker_tmdb.fetch_json", side_effect=AssertionError("no TMDB call")), \
         patch("modules.maker_monitor._monitor_today_local", return_value=date(2026, 7, 26)), \
         patch("services.tvdb.fetch_series_outline", side_effect=AssertionError("no TVDB call")):
        result = _check_show_status("1", {1}, "tmdb-key", 21, ("tvdb-key", ""), tally, tvdb_id=4242, status_cache=cache)

    assert result is None
    assert tally.counts["skipped_ended"] == 1


def test_check_show_status_tmdb_ended_never_skips_a_tvdb_checked_show():
    """TMDB splits some anthologies into ended one-season shows; TheTVDB decides when it's configured."""
    cache = StatusCache({"tmdb:1": _cached("Ended")})
    with patch("services.maker_tmdb.fetch_json", return_value=_monitor_payload()), \
         patch("modules.maker_monitor._monitor_today_local", return_value=date(2026, 7, 26)), \
         patch("services.tvdb.fetch_series_outline", return_value=_tvdb_outline(1, 2, next_aired="2026-08-01")), \
         patch("services.tvdb.fetch_season_episodes", return_value=_tvdb_episodes("2026-08-01")):
        result = _check_show_status("1", {1}, "tmdb-key", 21, ("tvdb-key", ""), tvdb_id=4242, status_cache=cache)

    assert result is not None
    assert result.season_number == 2


def test_check_show_status_skips_by_tmdb_status_without_a_tvdb_key():
    cache = StatusCache({"tmdb:1": _cached("Canceled")})
    with patch("services.maker_tmdb.fetch_json", side_effect=AssertionError("no TMDB call")), \
         patch("modules.maker_monitor._monitor_today_local", return_value=date(2026, 7, 26)):
        assert _check_show_status("1", {1}, "tmdb-key", 21, status_cache=cache) is None


def test_check_show_status_records_the_status_from_both_sources():
    cache = StatusCache()
    payload = {**_monitor_payload(next_season=2), "status": "Returning Series"}
    outline = {**_tvdb_outline(1, 2, last_aired="2025-12-01"), "status": "Ended"}
    with patch("services.maker_tmdb.fetch_json", return_value=payload), \
         patch("modules.maker_monitor._monitor_today_local", return_value=date(2026, 7, 26)), \
         patch("services.tvdb.fetch_series_outline", return_value=outline):
        assert _check_show_status("1", {1}, "tmdb-key", 21, ("tvdb-key", ""), tvdb_id=4242, status_cache=cache) is None
        # Untagged show: TMDB is fetched first, so its status is recorded before TVDB decides.
        assert _check_show_status("1", {1}, "tmdb-key", 21, ("tvdb-key", ""), status_cache=cache) is None

    entries = cache.dump()
    assert (entries["tvdb:4242"]["status"], entries["tvdb:4242"]["next_aired"]) == ("Ended", None)
    assert (entries["tmdb:1"]["status"], entries["tmdb:1"]["next_aired"]) == ("Returning Series", "2026-07-27")
    assert entries["tvdb:4242"]["checked"] == "2026-07-26"


def _merge_fixture():
    """Current run has Shark Week as Season 2026; the saved result kept it as Season 37."""
    current = [MakerMonitorLibraryResult(
        library_name="TV", library_type="TV", total_scanned=1, premieres_found=1, posters_needed=1,
        shows=[MakerMonitorShowResult(
            tmdb_id="3959", name="Shark Week", homepage="https://www.themoviedb.org/tv/3959",
            season_number=2026, date="2026-07-27", poster_exists=False, tvdb_id=81189,
        )],
    )]
    previous = {
        "range_start": "2026-07-20",
        "libraries": [{
            "library_name": "TV", "library_type": "TV",
            "shows": [{
                "tmdb_id": "3959", "name": "Shark Week", "season_number": 37,
                "date": "2026-07-27", "poster_exists": False, "tvdb_id": 81189,
            }],
        }],
    }
    return current, previous


def _merge_kwargs(current, previous, inventory):
    return dict(
        current_results=current,
        previous_payload=previous,
        reference_today=date(2026, 7, 26),
        retention_days=14,
        scanned_tmdb_ids={("TV", "TV"): {show["tmdb_id"] for lib in previous["libraries"] for show in lib["shows"]} | {"3959"}},
        scanned_seasons={("TV", "TV"): inventory},
        tvdb_credentials=("tvdb-key", ""),
    )


def test_merge_rekeys_retained_ordinal_season_and_drops_duplicate():
    current, previous = _merge_fixture()
    with patch("services.tvdb.fetch_series_seasons",
               return_value=_tvdb_year_rows(1988, 1989, 2025, 2026)):
        _, items_added = _merge_recent_missing_items(
            **_merge_kwargs(current, previous, {"3959": {1988, 1989, 2025}}))

    assert items_added == 0
    assert [show.season_number for show in current[0].shows] == [2026]


def test_merge_drops_same_date_duplicate_when_tvdb_is_down():
    import services.tvdb as tvdb_service
    current, previous = _merge_fixture()
    with patch("services.tvdb.fetch_series_seasons",
               side_effect=tvdb_service.TvdbError("TheTVDB is down")):
        _, items_added = _merge_recent_missing_items(
            **_merge_kwargs(current, previous, {"3959": {1988, 1989, 2025}}))

    assert items_added == 0
    assert [show.season_number for show in current[0].shows] == [2026]


def test_merge_still_retains_sequential_show_missing_from_current_run():
    current, previous = _merge_fixture()
    previous["libraries"][0]["shows"].append({
        "tmdb_id": "1234", "name": "Foundation", "season_number": 3,
        "date": "2026-07-21", "poster_exists": False, "tvdb_id": 999,
    })
    with patch("services.tvdb.fetch_series_seasons",
               return_value=_tvdb_year_rows(1, 2, 3)):
        _, items_added = _merge_recent_missing_items(
            **_merge_kwargs(current, previous, {"3959": {1988, 1989, 2025}, "1234": {1, 2}}))

    assert items_added == 1
    retained = [show for show in current[0].shows if show.tmdb_id == "1234"]
    assert len(retained) == 1
    assert retained[0].season_number == 3
    assert len(current[0].shows) == 2


def test_merge_drops_a_carried_item_whose_premiere_is_still_ahead():
    """Tulsa King: the saved result said Sep 20, the source now says Oct 16 (outside the window). Not re-carried."""
    current, previous = _merge_fixture()
    previous["libraries"][0]["shows"].append({
        "tmdb_id": "1234", "name": "Tulsa King", "season_number": 4,
        "date": "2026-08-10", "poster_exists": False, "tvdb_id": 999,
    })
    with patch("services.tvdb.fetch_series_seasons", return_value=_tvdb_year_rows(1, 2, 3, 4)):
        _, items_added = _merge_recent_missing_items(
            **_merge_kwargs(current, previous, {"3959": {1988, 1989, 2025}, "1234": {1, 2, 3}}))

    assert items_added == 0
    assert [show.tmdb_id for show in current[0].shows] == ["3959"]


def test_a_premiere_card_links_to_the_shows_tmdb_page_and_small_poster():
    with patch("services.maker_tmdb.fetch_json", return_value=_monitor_payload()), \
         patch("modules.maker_monitor._monitor_today_local", return_value=date(2026, 7, 26)), \
         patch("services.tvdb.fetch_series_outline", return_value=_tvdb_outline(1, 2, next_aired="2026-08-01")), \
         patch("services.tvdb.fetch_season_episodes", return_value=_tvdb_episodes("2026-08-01")):
        result = _check_show_status("1", {1}, "tmdb-key", 21, ("tvdb-key", ""), tvdb_id=4242)

    assert result.homepage == "https://www.themoviedb.org/tv/1"
    assert result.poster_url == "https://image.tmdb.org/t/p/w185/p.jpg"


def test_merge_gives_a_kept_show_its_tmdb_page_when_none_was_saved():
    current = [MakerMonitorLibraryResult(library_name="TV", library_type="TV", total_scanned=1, premieres_found=0, posters_needed=0, shows=[])]
    kept = {"tmdb_id": "1399", "name": "Game of Thrones", "season_number": 2, "date": "2026-07-22", "poster_exists": False, "first_air_year": "2011"}
    previous = {"range_start": "2026-07-20", "libraries": [{"library_name": "TV", "library_type": "TV", "shows": [kept]}]}

    _, items_added = _merge_recent_missing_items(
        current_results=current, previous_payload=previous, reference_today=date(2026, 7, 26), retention_days=14,
        scanned_tmdb_ids={("TV", "TV"): {"1399"}}, scanned_seasons={("TV", "TV"): {"1399": {1}}}, tvdb_credentials=("", ""))

    assert items_added == 1
    assert current[0].shows[0].homepage == "https://www.themoviedb.org/tv/1399"


def test_discovery_asks_the_chart_for_its_own_kind_and_links_each_item():
    config = MakerMonitorConfig(tmdb_api_key="k", discovery_languages=["en"])
    found = {
        "tv": {"results": [{"id": 1399, "name": "Game of Thrones", "first_air_date": "2026-07-01", "popularity": 9.0, "poster_path": "/got.jpg"}]},
        "movie": {"results": [{"id": 603, "title": "The Matrix", "release_date": "2026-07-02", "popularity": 8.0}]},
    }
    asked = []

    def fake_get(url, params=None, timeout=None):
        if url.endswith("/external_ids"):
            return _tmdb_resp({"imdb_id": None, "tvdb_id": None})
        asked.append((url, params.get("api_key"), params.get("with_original_language"), timeout))
        return _tmdb_resp(found[url.rsplit("/", 1)[-1]])

    with patch("services.tmdb.requests.get", side_effect=fake_get):
        shows = _fetch_discovery_items("tv", "2026-07-01", "2026-07-31", config, {}, {}, {}, {})
        movies = _fetch_discovery_items("movie", "2026-07-01", "2026-07-31", config, {}, {}, {}, {})

    assert asked == [("https://api.themoviedb.org/3/discover/tv", "k", "en", 10), ("https://api.themoviedb.org/3/discover/movie", "k", "en", 10)]
    assert (shows[0].homepage, shows[0].poster_url) == ("https://www.themoviedb.org/tv/1399", "https://image.tmdb.org/t/p/w185/got.jpg")
    assert (movies[0].homepage, movies[0].poster_url) == ("https://www.themoviedb.org/movie/603", "")


def test_a_monitor_run_needs_the_saved_tmdb_key(test_db):
    def refused():
        with pytest.raises(MonitorRefused) as caught:
            maker_monitor.run_maker_monitor_scan_internal(
                test_db, resolved_config=MakerMonitorConfig(), persist_config=False, notify_discord=False)
        return str(caught.value)

    assert refused() == "TMDB API key is not configured. Add it in Settings → General → API Keys."
    _seed_tmdb_key(test_db)
    assert refused() == "At least one monitor drive is required"
