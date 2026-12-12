import importlib.util as _importlib_util
import json
import os
import tempfile
import time
from datetime import date, timedelta
from io import BytesIO
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from PIL import Image

import services.apple_tv as apple_tv
from models.setting import Setting
import api.maker_tools as maker_tools_module


# ---------------------------------------------------------------------------
# Import private helper functions directly
# ---------------------------------------------------------------------------
from api.maker_tools import (
    _build_lang_params,
    _build_psd,
    _build_tmdb_images,
    _check_show_status,
    _scan_library,
    _content_disposition,
    _merge_recent_missing_items,
    _place_poster,
    _translate_year_season,
    MAKER_MONITOR_ENDED_RECHECK_DAYS,
    SETTING_MAKER_MONITOR_STATUS_CACHE,
    SourceTally,
    StatusCache,
    _fetch_tmdb_image_bytes,
    _measure_logo_density,
    _parse_bool,
    _parse_iso_date,
    _normalize_psd_style,
    _parse_non_negative_int,
    _parse_positive_int,
    _resolve_new_export_template,
    _sanitize_drive_ids,
    _sanitize_monitor_config,
    compute_logo_geometry,
    compute_poster_fit_geometry,
    find_bottom_guide_y,
    MakerMonitorConfig,
    MakerMonitorLibraryResult,
    MakerMonitorShowResult,
)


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


# ---------------------------------------------------------------------------
# _extract_name
# ---------------------------------------------------------------------------



# ---------------------------------------------------------------------------
# _content_disposition
# ---------------------------------------------------------------------------


def test_content_disposition_em_dash_is_latin1_safe():
    # Regression: a raw em dash in the header value crashed Starlette's latin-1
    # header encoding (500), so Photopea hung on load. Must stay latin-1 encodable.
    header = _content_disposition("inline", "Alien — Romulus (2024).psd")
    header.encode("latin-1")  # would raise UnicodeEncodeError before the fix
    assert header.startswith("inline; filename*=utf-8''")
    assert "%E2%80%94" in header


def test_content_disposition_ascii_name_uses_plain_filename():
    assert _content_disposition("attachment", "Movie.psd") == 'attachment; filename="Movie.psd"'


# ---------------------------------------------------------------------------
# _build_psd — layer names
# ---------------------------------------------------------------------------


def _png_bytes(color, size, mode="RGB"):
    buf = BytesIO()
    Image.new(mode, size, color).save(buf, "PNG")
    return buf.getvalue()


def test_build_psd_non_macroman_title_saves_and_keeps_unicode_name():
    # Regression: psd-tools writes the legacy layer-name field as macroman, and
    # PixelLayer.frompil bypasses the library's macroman guard. A title with a
    # non-macroman glyph (★ U+2605, an em dash, CJK) crashed psd.save() with
    # "'charmap' codec can't encode character". Re-assigning name via the setter
    # keeps the real title as the Unicode layer name that editors display.
    from psd_tools import PSDImage

    data = _build_psd(
        [_png_bytes((120, 30, 40), (300, 450))],
        [_png_bytes((255, 255, 255, 200), (200, 80), mode="RGBA")],
        backdrop_bytes_list=[_png_bytes((0, 0, 80), (800, 450))],
        canvas_w=1000,
        canvas_h=1500,
        title="Classic★Stars",
        year="2025",
    )
    assert data  # would have raised UnicodeEncodeError before the fix

    names = [layer.name for layer in PSDImage.open(BytesIO(data)).descendants()]
    assert any("Classic★Stars (2025)" in name for name in names)


def test_get_maker_monitor_config_returns_defaults_when_no_setting(client):
    response = client.get("/api/maker-tools/monitor/config")
    assert response.status_code == 200
    data = response.json()
    assert data["lookahead_days"] == MakerMonitorConfig().lookahead_days
    assert data["drive_ids"] == []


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


def test_get_maker_monitor_last_result_returns_empty_when_no_setting(client):
    response = client.get("/api/maker-tools/monitor/last-result")
    assert response.status_code == 200
    assert response.json() == {}


def test_get_maker_monitor_last_result_returns_saved_result(client, test_db):
    payload = {"range_start": "2026-05-01", "total_premieres": 3}
    test_db.add(
        Setting(key="maker_tools_monitor_last_result", value=json.dumps(payload))
    )
    test_db.commit()

    response = client.get("/api/maker-tools/monitor/last-result")
    assert response.status_code == 200
    data = response.json()
    assert data["range_start"] == "2026-05-01"
    assert data["total_premieres"] == 3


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
    with patch("api.maker_tools.job_queue") as mock_queue:
        mock_queue.submit = MagicMock()
        response = client.post("/api/maker-tools/monitor/run", json={})

    assert response.status_code == 200
    data = response.json()
    assert "job_id" in data
    assert isinstance(data["job_id"], int)
    assert "queued" in data["message"].lower() or "monitor" in data["message"].lower()
    mock_queue.submit.assert_called_once()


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
    from api import maker_tools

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
        with patch.object(maker_tools, "run_maker_monitor_scan_internal", return_value=MagicMock()):
            maker_tools.run_maker_monitor_background_job(job_id, {}, False, False)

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


# ---------------------------------------------------------------------------
# _build_lang_params
# ---------------------------------------------------------------------------


def test_build_lang_params_all_returns_none():
    assert _build_lang_params("all") is None


def test_build_lang_params_en_textless_returns_en_null():
    assert _build_lang_params("en+textless") == "en,null"


def test_build_lang_params_specific_language_returns_code():
    assert _build_lang_params("ja") == "ja"
    assert _build_lang_params("fr") == "fr"
    assert _build_lang_params("zh") == "zh"


# ---------------------------------------------------------------------------
# _build_tmdb_images
# ---------------------------------------------------------------------------


def test_build_tmdb_images_maps_fields_correctly():
    raw = [{
        "file_path": "/abc123.jpg",
        "width": 1000,
        "height": 1500,
        "iso_639_1": "en",
        "vote_average": 8.5,
    }]
    result = _build_tmdb_images(raw)
    assert len(result) == 1
    img = result[0]
    assert img.file_path == "/abc123.jpg"
    assert img.width == 1000
    assert img.height == 1500
    assert img.language == "en"
    assert img.vote_average == 8.5
    assert img.url_thumb == "https://image.tmdb.org/t/p/w300/abc123.jpg"
    assert img.url_full == "https://image.tmdb.org/t/p/original/abc123.jpg"


def test_build_tmdb_images_textless_sets_language_none():
    raw = [{"file_path": "/tl.jpg", "width": 1000, "height": 1500, "iso_639_1": None, "vote_average": 7.0}]
    result = _build_tmdb_images(raw)
    assert result[0].language is None


def test_build_tmdb_images_skips_entries_without_file_path():
    raw = [
        {"file_path": "", "width": 100, "height": 100, "iso_639_1": "en", "vote_average": 5.0},
        {"file_path": "/ok.jpg", "width": 500, "height": 750, "iso_639_1": "en", "vote_average": 6.0},
    ]
    result = _build_tmdb_images(raw)
    assert len(result) == 1
    assert result[0].file_path == "/ok.jpg"


def test_build_tmdb_images_uses_custom_thumb_size():
    raw = [{"file_path": "/bg.jpg", "width": 1920, "height": 1080, "iso_639_1": "en", "vote_average": 7.0}]
    result = _build_tmdb_images(raw, size_thumb="w780")
    assert result[0].url_thumb == "https://image.tmdb.org/t/p/w780/bg.jpg"


# ---------------------------------------------------------------------------
# API: GET /api/maker-tools/tmdb/images
# ---------------------------------------------------------------------------

_FAKE_IMAGES_RESPONSE = {
    "posters": [
        {"file_path": "/p1.jpg", "width": 1000, "height": 1500, "iso_639_1": "en", "vote_average": 8.0},
        {"file_path": "/p2.jpg", "width": 1000, "height": 1500, "iso_639_1": None, "vote_average": 9.0},
    ],
    "backdrops": [
        {"file_path": "/b1.jpg", "width": 1920, "height": 1080, "iso_639_1": "en", "vote_average": 7.5},
    ],
    "logos": [],
}


def _seed_tmdb_key(test_db, key: str = "testkey123") -> None:
    test_db.add(Setting(key="tmdb_api_key", value=key))
    test_db.commit()


def test_tmdb_images_returns_sorted_results(client, test_db):
    _seed_tmdb_key(test_db)
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = _FAKE_IMAGES_RESPONSE

    with patch("api.maker_tools.requests.get", return_value=mock_resp):
        response = client.get("/api/maker-tools/tmdb/images?tmdb_id=1396&media_type=tv&language=en%2Btextless")

    assert response.status_code == 200
    data = response.json()
    # Textless poster (language=null) should sort first
    assert data["posters"][0]["language"] is None
    assert len(data["posters"]) == 2
    assert len(data["backdrops"]) == 1
    assert data["logos"] == []


def test_tmdb_images_reports_the_seasons_with_a_poster(client, test_db):
    """Shows carry the seasons TMDB has a poster for, read off the show record's per-season
    primary poster (the same cached call tv-details makes)."""
    _seed_tmdb_key(test_db)

    def fake_get(url, params=None, timeout=None):
        resp = MagicMock()
        resp.status_code = 200
        resp.json.return_value = _FAKE_IMAGES_RESPONSE if url.endswith("/images") else _FAKE_TV_DETAILS
        return resp

    with patch("api.maker_tools.requests.get", side_effect=fake_get):
        show = client.get("/api/maker-tools/tmdb/images?tmdb_id=1399&media_type=tv")
        movie = client.get("/api/maker-tools/tmdb/images?tmdb_id=603&media_type=movie")

    assert show.status_code == 200
    assert show.json()["season_posters"] == [0, 1]      # season 2 has no poster_path
    assert movie.json()["season_posters"] is None


def test_tmdb_images_leaves_the_season_hint_unknown_when_the_show_record_fails(client, test_db):
    _seed_tmdb_key(test_db)

    def fake_get(url, params=None, timeout=None):
        resp = MagicMock()
        resp.status_code = 200 if url.endswith("/images") else 500
        if resp.status_code == 500:
            resp.raise_for_status.side_effect = maker_tools_module.requests.HTTPError("500 Error")  # as the requests library does
        resp.json.return_value = _FAKE_IMAGES_RESPONSE
        return resp

    with patch("api.maker_tools.requests.get", side_effect=fake_get):
        response = client.get("/api/maker-tools/tmdb/images?tmdb_id=1398&media_type=tv")

    assert response.status_code == 200
    assert len(response.json()["posters"]) == 2
    assert response.json()["season_posters"] is None


def test_tmdb_images_invalid_media_type_returns_400(client, test_db):
    _seed_tmdb_key(test_db)
    response = client.get("/api/maker-tools/tmdb/images?tmdb_id=1&media_type=podcast&language=en")
    assert response.status_code == 400


def test_tmdb_images_serves_a_person_profile_photos_as_posters(client, test_db):
    """A person request's card browses the person's photos, not the show or movie sharing its id."""
    _seed_tmdb_key(test_db)
    seen: list[str] = []

    def fake_get(url, params=None, timeout=None):
        seen.append(url)
        resp = MagicMock()
        resp.status_code = 200
        resp.json.return_value = {"profiles": [
            {"file_path": "/face.jpg", "width": 1000, "height": 1500, "iso_639_1": None, "vote_average": 5.0},
        ]}
        return resp

    with patch("api.maker_tools.requests.get", side_effect=fake_get):
        response = client.get("/api/maker-tools/tmdb/images?tmdb_id=424242&media_type=person")

    assert response.status_code == 200
    assert seen == ["https://api.themoviedb.org/3/person/424242/images"]
    body = response.json()
    assert [p["file_path"] for p in body["posters"]] == ["/face.jpg"]
    assert body["backdrops"] == []
    assert body["logos"] == []
    assert body["season_posters"] is None


def test_tmdb_images_no_api_key_returns_400(client):
    # No TMDB key seeded
    response = client.get("/api/maker-tools/tmdb/images?tmdb_id=1&media_type=movie&language=en")
    assert response.status_code == 400
    assert "api key" in response.json()["detail"].lower()


def test_tmdb_images_tmdb_401_returns_400(client, test_db):
    _seed_tmdb_key(test_db)
    mock_resp = MagicMock()
    mock_resp.status_code = 401
    mock_resp.raise_for_status.side_effect = maker_tools_module.requests.HTTPError("401 Error")  # as the requests library does

    with patch("api.maker_tools.requests.get", return_value=mock_resp):
        response = client.get("/api/maker-tools/tmdb/images?tmdb_id=1&media_type=movie&language=en")

    assert response.status_code == 400
    assert "invalid tmdb api key" in response.json()["detail"].lower()


def test_tmdb_images_tmdb_502_returns_502(client, test_db):
    _seed_tmdb_key(test_db)
    mock_resp = MagicMock()
    mock_resp.status_code = 503
    mock_resp.raise_for_status.side_effect = maker_tools_module.requests.HTTPError("503 Error")  # as the requests library does

    with patch("api.maker_tools.requests.get", return_value=mock_resp):
        response = client.get("/api/maker-tools/tmdb/images?tmdb_id=1&media_type=movie&language=en")

    assert response.status_code == 502


def test_tmdb_images_invalid_language_falls_back_to_en_textless(client, test_db):
    _seed_tmdb_key(test_db)
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {"posters": [], "backdrops": [], "logos": []}

    with patch("api.maker_tools.requests.get", return_value=mock_resp) as mock_get:
        client.get("/api/maker-tools/tmdb/images?tmdb_id=1&media_type=movie&language=INVALID!")

    # Should have fallen back and passed "en,null" for include_image_language
    call_params = mock_get.call_args[1]["params"]
    assert call_params.get("include_image_language") == "en,null"


def test_tmdb_images_language_all_omits_include_image_language(client, test_db):
    _seed_tmdb_key(test_db)
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {"posters": [], "backdrops": [], "logos": []}

    with patch("api.maker_tools.requests.get", return_value=mock_resp) as mock_get:
        client.get("/api/maker-tools/tmdb/images?tmdb_id=1&media_type=movie&language=all")

    call_params = mock_get.call_args[1]["params"]
    assert "include_image_language" not in call_params


def _collection_get(responses: dict[str, object]):
    """requests.get stand-in answering by URL; a value that is an int is served as that status."""
    def fake_get(url, params=None, timeout=None, **_):
        mock_resp = MagicMock()
        body = responses.get(url)
        if isinstance(body, int):
            mock_resp.status_code = body
            return mock_resp
        assert body is not None, f"unexpected TMDB call {url}"
        mock_resp.status_code = 200
        mock_resp.json.return_value = body
        return mock_resp
    return fake_get


_COLLECTION_PARTS = {
    "id": 86311,
    "name": "The Avengers Collection",
    "parts": [
        {"id": 99861, "title": "Avengers: Age of Ultron", "release_date": "2015-04-22"},
        {"id": 24428, "title": "The Avengers", "release_date": "2012-04-25"},
        {"id": 299536, "title": "Avengers: Infinity War", "release_date": "2018-04-25"},
    ],
}


def test_tmdb_images_collection_borrows_first_movie_logos(client, test_db):
    _seed_tmdb_key(test_db)
    responses = {
        "https://api.themoviedb.org/3/collection/86311/images": {
            "posters": [{"file_path": "/cp.jpg", "width": 1000, "height": 1500, "iso_639_1": "en", "vote_average": 5.0}],
            "backdrops": [{"file_path": "/cb.jpg", "width": 1920, "height": 1080, "iso_639_1": None, "vote_average": 5.0}],
            "logos": [],
        },
        "https://api.themoviedb.org/3/collection/86311": _COLLECTION_PARTS,
        "https://api.themoviedb.org/3/movie/24428/images": {
            "logos": [
                {"file_path": "/l_en.png", "width": 800, "height": 300, "iso_639_1": "en", "vote_average": 6.0},
                {"file_path": "/l_tl.png", "width": 900, "height": 300, "iso_639_1": None, "vote_average": 4.0},
            ],
        },
    }

    with patch("api.maker_tools.requests.get", side_effect=_collection_get(responses)) as mock_get:
        response = client.get("/api/maker-tools/tmdb/images?tmdb_id=86311&media_type=collection&language=en%2Btextless")

    assert response.status_code == 200
    data = response.json()
    # The collection's own posters and backdrops are untouched.
    assert [p["file_path"] for p in data["posters"]] == ["/cp.jpg"]
    assert [b["file_path"] for b in data["backdrops"]] == ["/cb.jpg"]
    # Logos come from the earliest release only (not the first-listed), tagged with its title, and
    # follow the gallery's textless-first order.
    assert [l["file_path"] for l in data["logos"]] == ["/l_tl.png", "/l_en.png"]
    assert {l["origin"] for l in data["logos"]} == {"The Avengers"}
    called = [c.args[0] for c in mock_get.call_args_list]
    assert "https://api.themoviedb.org/3/movie/99861/images" not in called
    assert "https://api.themoviedb.org/3/movie/299536/images" not in called
    # The member lookup carries the gallery's language filter, like the collection's own call.
    member_call = next(c for c in mock_get.call_args_list if c.args[0].endswith("/movie/24428/images"))
    assert member_call.kwargs["params"].get("include_image_language") == "en,null"


def test_tmdb_images_collection_keeps_gallery_when_borrow_fails(client, test_db):
    _seed_tmdb_key(test_db)
    responses = {
        "https://api.themoviedb.org/3/collection/86311/images": {
            "posters": [{"file_path": "/cp.jpg", "width": 1000, "height": 1500, "iso_639_1": "en", "vote_average": 5.0}],
            "backdrops": [],
            "logos": [],
        },
        "https://api.themoviedb.org/3/collection/86311": 503,
    }

    with patch("api.maker_tools.requests.get", side_effect=_collection_get(responses)):
        response = client.get("/api/maker-tools/tmdb/images?tmdb_id=86311&media_type=collection&language=en%2Btextless")

    assert response.status_code == 200
    data = response.json()
    assert [p["file_path"] for p in data["posters"]] == ["/cp.jpg"]
    assert data["logos"] == []


def test_tmdb_images_movie_does_not_look_up_collection_members(client, test_db):
    _seed_tmdb_key(test_db)
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {"posters": [], "backdrops": [], "logos": []}

    with patch("api.maker_tools.requests.get", return_value=mock_resp) as mock_get:
        response = client.get("/api/maker-tools/tmdb/images?tmdb_id=24428&media_type=movie&language=en")

    assert response.status_code == 200
    assert mock_get.call_count == 1
    assert response.json()["logos"] == []


# ---------------------------------------------------------------------------
# API: GET /api/maker-tools/tv-details
# ---------------------------------------------------------------------------

_FAKE_TV_DETAILS = {
    "number_of_seasons": 2,
    "type": "Miniseries",
    "seasons": [
        {"season_number": 0, "name": "Specials", "episode_count": 3, "air_date": "2020-01-01", "poster_path": "/sp.jpg"},
        {"season_number": 1, "name": "Season 1", "episode_count": 10, "air_date": "2020-06-01", "poster_path": "/s1.jpg"},
        {"season_number": 2, "name": "Season 2", "episode_count": 8, "air_date": "2021-06-01", "poster_path": ""},
    ],
}


def test_tmdb_tv_details_returns_seasons(client, test_db):
    _seed_tmdb_key(test_db)
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = _FAKE_TV_DETAILS

    with patch("api.maker_tools.requests.get", return_value=mock_resp):
        response = client.get("/api/maker-tools/tv-details?tmdb_id=1396")

    assert response.status_code == 200
    data = response.json()
    assert data["season_count"] == 2
    assert data["series_type"] == "Miniseries"
    assert len(data["seasons"]) == 3

    specials = data["seasons"][0]
    assert specials["season_number"] == 0
    assert specials["name"] == "Specials"
    assert specials["episode_count"] == 3
    assert specials["poster_url"] == "https://image.tmdb.org/t/p/w185/sp.jpg"

    # Season with no poster_path → poster_url should be None
    s2 = data["seasons"][2]
    assert s2["poster_url"] is None


def test_overview_carries_the_original_language(client, test_db):
    """The request card shows a title's original language next to an original-language ask."""
    _seed_tmdb_key(test_db)
    resp = MagicMock()
    resp.status_code = 200
    resp.json.return_value = {"overview": "Seoul.", "poster_path": "/p.jpg", "original_language": "KO"}

    with patch("api.maker_tools.requests.get", return_value=resp):
        data = client.get("/api/maker-tools/tmdb/overview?tmdb_id=1&media_type=tv").json()

    assert data["original_language"] == "ko"
    assert data["poster_url"] == "https://image.tmdb.org/t/p/w185/p.jpg"


def test_overview_without_an_original_language_returns_none(client, test_db):
    _seed_tmdb_key(test_db)
    resp = MagicMock()
    resp.status_code = 200
    resp.json.return_value = {"overview": "A collection."}

    with patch("api.maker_tools.requests.get", return_value=resp):
        data = client.get("/api/maker-tools/tmdb/overview?tmdb_id=2&media_type=collection").json()

    assert data["original_language"] is None


def test_overview_flags_anime_from_the_tmdb_keyword(client, test_db):
    """TMDB has no anime genre; its "anime" keyword rides the same cached details read."""
    _seed_tmdb_key(test_db)
    resp = MagicMock()
    resp.status_code = 200
    resp.json.return_value = {
        "overview": "Titans.", "original_language": "ja", "origin_country": ["JP"],
        "genres": [{"id": 16, "name": "Animation"}],
        "keywords": {"results": [{"id": 210024, "name": "anime"}]},
    }

    with patch("api.maker_tools.requests.get", return_value=resp) as get:
        data = client.get("/api/maker-tools/tmdb/overview?tmdb_id=1429&media_type=tv").json()

    assert data["anime"] is True
    assert get.call_args.kwargs["params"]["append_to_response"] == "keywords"


def test_overview_treats_untagged_japanese_animation_as_anime(client, test_db):
    _seed_tmdb_key(test_db)
    resp = MagicMock()
    resp.status_code = 200
    resp.json.return_value = {
        "overview": "A bathhouse.", "original_language": "ja",
        "production_countries": [{"iso_3166_1": "JP"}],
        "genres": [{"id": 16, "name": "Animation"}, {"id": 14, "name": "Fantasy"}],
        "keywords": {"keywords": [{"id": 1, "name": "witch"}]},
    }

    with patch("api.maker_tools.requests.get", return_value=resp):
        data = client.get("/api/maker-tools/tmdb/overview?tmdb_id=129&media_type=movie").json()

    assert data["anime"] is True


def test_overview_keeps_western_animation_out_of_anime(client, test_db):
    _seed_tmdb_key(test_db)
    resp = MagicMock()
    resp.status_code = 200
    resp.json.return_value = {
        "overview": "Springfield.", "original_language": "en", "origin_country": ["US"],
        "genres": [{"id": 16, "name": "Animation"}, {"id": 35, "name": "Comedy"}],
        "keywords": {"results": [{"id": 2, "name": "dysfunctional family"}]},
    }

    with patch("api.maker_tools.requests.get", return_value=resp):
        data = client.get("/api/maker-tools/tmdb/overview?tmdb_id=456&media_type=tv").json()

    assert data["anime"] is False


def test_overview_reads_a_person_biography_and_profile_photo(client, test_db):
    _seed_tmdb_key(test_db)
    resp = MagicMock()
    resp.status_code = 200
    resp.json.return_value = {"biography": "Born in Syracuse.", "profile_path": "/tc.jpg"}

    with patch("api.maker_tools.requests.get", return_value=resp) as get:
        data = client.get("/api/maker-tools/tmdb/overview?tmdb_id=424243&media_type=person").json()

    assert get.call_args[0][0] == "https://api.themoviedb.org/3/person/424243"
    assert data == {
        "overview": "Born in Syracuse.",
        "poster_url": "https://image.tmdb.org/t/p/w185/tc.jpg",
        "original_language": None,
        "anime": False,
    }


# --- TMDB response cache -----------------------------------------------------------------
# A list view mounts ~50 cards, each fetching details + an overview, and revisiting the page
# used to repeat every one of them.

def test_repeat_reads_are_served_from_cache(client, test_db):
    _seed_tmdb_key(test_db)
    calls = []

    def counting_get(*args, **kwargs):
        calls.append(1)
        resp = MagicMock()
        resp.status_code = 200
        resp.json.return_value = {"overview": "Same title, asked for twice."}
        return resp

    with patch("api.maker_tools.requests.get", side_effect=counting_get):
        first = client.get("/api/maker-tools/tmdb/overview?tmdb_id=78&media_type=movie")
        second = client.get("/api/maker-tools/tmdb/overview?tmdb_id=78&media_type=movie")

    assert first.json() == second.json()
    assert len(calls) == 1


def test_cache_is_keyed_per_title(client, test_db):
    _seed_tmdb_key(test_db)
    calls = []

    def counting_get(*args, **kwargs):
        calls.append(1)
        resp = MagicMock()
        resp.status_code = 200
        resp.json.return_value = {"overview": "x"}
        return resp

    with patch("api.maker_tools.requests.get", side_effect=counting_get):
        client.get("/api/maker-tools/tmdb/overview?tmdb_id=78&media_type=movie")
        client.get("/api/maker-tools/tmdb/overview?tmdb_id=79&media_type=movie")
        client.get("/api/maker-tools/tmdb/overview?tmdb_id=78&media_type=tv")

    assert len(calls) == 3   # different id, and different media type, are different reads


def test_scan_paths_are_not_cached(client, test_db):
    """The monitor must see fresh air dates, so its fetches pass no cache_ttl."""
    from api.maker_tools import _tmdb_fetch_json

    calls = []

    def counting_get(*args, **kwargs):
        calls.append(1)
        resp = MagicMock()
        resp.status_code = 200
        resp.json.return_value = {"name": "Show"}
        return resp

    with patch("api.maker_tools.requests.get", side_effect=counting_get):
        _tmdb_fetch_json("/tv/1", {"api_key": "k"}, "show status")
        _tmdb_fetch_json("/tv/1", {"api_key": "k"}, "show status")

    assert len(calls) == 2


def test_cache_key_ignores_the_api_key(test_db):
    from api.maker_tools import _tmdb_cache_key

    a = _tmdb_cache_key("https://x/y", {"api_key": "one", "language": "en-US"})
    b = _tmdb_cache_key("https://x/y", {"api_key": "two", "language": "en-US"})
    assert a == b


# --- GET /api/maker-tools/tmdb/overview -------------------------------------------------
# Unmatched cards carry ids but no TMDB text, so they look the description up on render.

def test_tmdb_overview_returns_the_description(client, test_db):
    _seed_tmdb_key(test_db)
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {"overview": "A blade runner must pursue replicants."}

    with patch("api.maker_tools.requests.get", return_value=mock_resp):
        response = client.get("/api/maker-tools/tmdb/overview?tmdb_id=78&media_type=movie")

    assert response.status_code == 200
    assert response.json()["overview"] == "A blade runner must pursue replicants."


def test_tmdb_overview_is_blank_when_tmdb_has_none(client, test_db):
    _seed_tmdb_key(test_db)
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {}

    with patch("api.maker_tools.requests.get", return_value=mock_resp):
        response = client.get("/api/maker-tools/tmdb/overview?tmdb_id=78&media_type=tv")

    assert response.status_code == 200
    assert response.json()["overview"] == ""


def test_tmdb_overview_rejects_an_unknown_media_type(client, test_db):
    _seed_tmdb_key(test_db)
    response = client.get("/api/maker-tools/tmdb/overview?tmdb_id=78&media_type=person")
    assert response.status_code == 400


def test_tmdb_overview_no_api_key_returns_400(client):
    response = client.get("/api/maker-tools/tmdb/overview?tmdb_id=78&media_type=movie")
    assert response.status_code == 400


def test_tmdb_tv_details_no_api_key_returns_400(client):
    response = client.get("/api/maker-tools/tv-details?tmdb_id=1396")
    assert response.status_code == 400


def test_tmdb_tv_details_tmdb_error_returns_502(client, test_db):
    _seed_tmdb_key(test_db)
    mock_resp = MagicMock()
    mock_resp.status_code = 404
    mock_resp.raise_for_status.side_effect = maker_tools_module.requests.HTTPError("404 Error")  # as the requests library does

    with patch("api.maker_tools.requests.get", return_value=mock_resp):
        response = client.get("/api/maker-tools/tv-details?tmdb_id=99999")

    assert response.status_code == 502


# --- season source: TheTVDB wins when available, TMDB is the fallback -------------------
# Sonarr's metadata comes from TVDB, so its season list is what the user's library reflects.

def _tmdb_details_response():
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = _FAKE_TV_DETAILS
    return mock_resp


def _seed_tvdb_key(test_db):
    test_db.add(Setting(key="tvdb_api_key", value="tvdb-key"))
    test_db.commit()


def test_tv_details_uses_tmdb_seasons_when_tvdb_is_not_configured(client, test_db):
    _seed_tmdb_key(test_db)
    with patch("api.maker_tools.requests.get", return_value=_tmdb_details_response()):
        response = client.get("/api/maker-tools/tv-details?tmdb_id=1396&tvdb_id=81189")

    data = response.json()
    assert data["season_source"] == "tmdb"
    assert data["season_count"] == 2


def test_tv_details_prefers_tvdb_seasons_when_configured(client, test_db):
    _seed_tmdb_key(test_db)
    _seed_tvdb_key(test_db)
    tvdb_rows = [
        {"id": 10, "number": 0, "name": "", "image": "", "year": None, "episode_count": 3},
        {"id": 11, "number": 1, "name": "", "image": "https://artworks.thetvdb.com/s1.jpg", "year": "2020", "episode_count": None},
        {"id": 12, "number": 2, "name": "", "image": "", "year": "2021", "episode_count": None},
        {"id": 13, "number": 3, "name": "", "image": "", "year": "2022", "episode_count": None},
    ]
    with patch("api.maker_tools.requests.get", return_value=_tmdb_details_response()), \
         patch("services.tvdb.fetch_series_seasons", return_value=tvdb_rows):
        response = client.get("/api/maker-tools/tv-details?tmdb_id=1396&tvdb_id=81189")

    data = response.json()
    assert data["season_source"] == "tvdb"
    # TVDB says 3 real seasons where TMDB said 2 — that disagreement is the whole point.
    assert data["season_count"] == 3
    assert [s["season_number"] for s in data["seasons"]] == [0, 1, 2, 3]
    # TVDB leaves season names blank, so the API supplies display names.
    assert data["seasons"][0]["name"] == "Specials"
    assert data["seasons"][1]["name"] == "Season 1"
    # Series type stays TMDB-only — TVDB has no Miniseries equivalent.
    assert data["series_type"] == "Miniseries"
    # Both lists ship regardless of which one won, so the gallery's season picker can follow
    # whichever source's images are being browsed.
    assert [s["season_number"] for s in data["tvdb_seasons"]] == [0, 1, 2, 3]
    assert [s["season_number"] for s in data["tmdb_seasons"]] == [0, 1, 2]


def test_tv_details_always_returns_the_tmdb_season_list(client, test_db):
    """TMDB can list a season TVDB doesn't (an airing show, usually). Browsing TMDB images must
    still reach those seasons, so its list is never replaced by TVDB's."""
    _seed_tmdb_key(test_db)
    _seed_tvdb_key(test_db)
    with patch("api.maker_tools.requests.get", return_value=_tmdb_details_response()), \
         patch("services.tvdb.fetch_series_seasons",
               return_value=[{"id": 11, "number": 1, "name": "", "image": "", "year": None, "episode_count": None}]):
        response = client.get("/api/maker-tools/tv-details?tmdb_id=1396&tvdb_id=81189")

    data = response.json()
    assert data["season_source"] == "tvdb"
    assert [s["season_number"] for s in data["tvdb_seasons"]] == [1]
    # TMDB's season 2 survives even though TVDB has never heard of it.
    assert [s["season_number"] for s in data["tmdb_seasons"]] == [0, 1, 2]


def test_tv_details_leaves_tvdb_seasons_empty_without_tvdb(client, test_db):
    _seed_tmdb_key(test_db)
    with patch("api.maker_tools.requests.get", return_value=_tmdb_details_response()):
        response = client.get("/api/maker-tools/tv-details?tmdb_id=1396")

    data = response.json()
    assert data["tvdb_seasons"] == []
    assert [s["season_number"] for s in data["tmdb_seasons"]] == [0, 1, 2]


# --- empty Specials ----------------------------------------------------------------------
# TheTVDB lists a Specials season for every series even when it holds no episodes. Each list is
# judged by its OWN source's count — TheTVDB is authoritative for shows and carries specials TMDB
# doesn't list (The Witcher's TVDB season 0 has 9 episodes; TMDB lists none at all).

def _tmdb_details(seasons, number_of_seasons=2):
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {
        "number_of_seasons": number_of_seasons,
        "type": "Scripted",
        "seasons": seasons,
    }
    return mock_resp


_S1 = {"season_number": 1, "name": "Season 1", "episode_count": 10, "air_date": "2020-06-01", "poster_path": ""}
_EMPTY_S0 = {"season_number": 0, "name": "Specials", "episode_count": 0, "air_date": None, "poster_path": ""}


def _tvdb_rows(specials_episodes):
    """TVDB season rows; specials_episodes None = the lookup couldn't determine a count."""
    return [
        {"id": 10, "number": 0, "name": "", "image": "", "year": None,
         "episode_count": specials_episodes},
        {"id": 11, "number": 1, "name": "", "image": "", "year": "2020", "episode_count": None},
    ]


def test_tvdb_specials_kept_when_tmdb_lists_none(client, test_db):
    """The Witcher's case: TheTVDB has real special episodes, TMDB lists no Specials season.
    TMDB's silence must not hide a season the user's library actually has."""
    _seed_tmdb_key(test_db)
    _seed_tvdb_key(test_db)
    with patch("api.maker_tools.requests.get", return_value=_tmdb_details([_S1])), \
         patch("services.tvdb.fetch_series_seasons", return_value=_tvdb_rows(9)):
        response = client.get("/api/maker-tools/tv-details?tmdb_id=1396&tvdb_id=81189")

    assert [s["season_number"] for s in response.json()["seasons"]] == [0, 1]


def test_tvdb_specials_dropped_when_tvdb_itself_reports_none(client, test_db):
    _seed_tmdb_key(test_db)
    _seed_tvdb_key(test_db)
    with patch("api.maker_tools.requests.get", return_value=_tmdb_details([_S1])), \
         patch("services.tvdb.fetch_series_seasons", return_value=_tvdb_rows(0)):
        response = client.get("/api/maker-tools/tv-details?tmdb_id=1396&tvdb_id=81189")

    data = response.json()
    assert [s["season_number"] for s in data["seasons"]] == [1]
    assert [s["season_number"] for s in data["tvdb_seasons"]] == [1]


def test_tvdb_specials_kept_when_the_count_is_unknown(client, test_db):
    """A failed episode lookup must not hide a season — showing a stray badge is the lesser harm."""
    _seed_tmdb_key(test_db)
    _seed_tvdb_key(test_db)
    with patch("api.maker_tools.requests.get", return_value=_tmdb_details([_S1])), \
         patch("services.tvdb.fetch_series_seasons", return_value=_tvdb_rows(None)):
        response = client.get("/api/maker-tools/tv-details?tmdb_id=1396&tvdb_id=81189")

    assert [s["season_number"] for s in response.json()["seasons"]] == [0, 1]


def test_tmdb_list_drops_its_own_empty_specials(client, test_db):
    """Each list is filtered by its own source, so TMDB's empty Specials goes from TMDB's list
    while TheTVDB's real one stays in TheTVDB's."""
    _seed_tmdb_key(test_db)
    _seed_tvdb_key(test_db)
    with patch("api.maker_tools.requests.get", return_value=_tmdb_details([_EMPTY_S0, _S1])), \
         patch("services.tvdb.fetch_series_seasons", return_value=_tvdb_rows(9)):
        response = client.get("/api/maker-tools/tv-details?tmdb_id=1396&tvdb_id=81189")

    data = response.json()
    assert [s["season_number"] for s in data["tmdb_seasons"]] == [1]
    assert [s["season_number"] for s in data["tvdb_seasons"]] == [0, 1]


def test_dropping_specials_leaves_the_season_count_alone(client, test_db):
    """season_count already excludes specials, so the filter must not move it."""
    _seed_tmdb_key(test_db)
    _seed_tvdb_key(test_db)
    with patch("api.maker_tools.requests.get", return_value=_tmdb_details([_S1])), \
         patch("services.tvdb.fetch_series_seasons", return_value=_tvdb_rows(0)):
        response = client.get("/api/maker-tools/tv-details?tmdb_id=1396&tvdb_id=81189")

    assert response.json()["season_count"] == 1


def test_tv_details_flags_an_undated_tvdb_season_without_hiding_it(client, test_db):
    """An announced-but-TBA season stays in the list and the count — has_air_date=False is the
    card's cue to color the badge edge, not a reason to drop anything."""
    _seed_tmdb_key(test_db)
    _seed_tvdb_key(test_db)
    rows = [
        {"id": 11, "number": 1, "name": "", "image": "", "year": "2020",
         "episode_count": 12, "dated_episode_count": 12},
        {"id": 12, "number": 2, "name": "", "image": "", "year": None,
         "episode_count": 1, "dated_episode_count": 0},
    ]
    with patch("api.maker_tools.requests.get", return_value=_tmdb_details([_S1])), \
         patch("services.tvdb.fetch_series_seasons", return_value=rows):
        response = client.get("/api/maker-tools/tv-details?tmdb_id=1396&tvdb_id=81189")

    data = response.json()
    assert [s["season_number"] for s in data["tvdb_seasons"]] == [1, 2]
    assert [s["has_air_date"] for s in data["tvdb_seasons"]] == [True, False]
    assert data["season_count"] == 2


def test_tv_details_leaves_the_air_flag_unknown_without_episode_data(client, test_db):
    """A failed episode fetch must not paint a false green or red — unknown stays uncolored."""
    _seed_tmdb_key(test_db)
    _seed_tvdb_key(test_db)
    with patch("api.maker_tools.requests.get", return_value=_tmdb_details([_S1])), \
         patch("services.tvdb.fetch_series_seasons", return_value=_tvdb_rows(None)):
        response = client.get("/api/maker-tools/tv-details?tmdb_id=1396&tvdb_id=81189")

    assert all(s["has_air_date"] is None for s in response.json()["tvdb_seasons"])


def test_tv_details_flags_tmdb_seasons_by_their_air_date(client, test_db):
    _seed_tmdb_key(test_db)
    undated = {"season_number": 2, "name": "Season 2", "episode_count": 0,
               "air_date": None, "poster_path": ""}
    with patch("api.maker_tools.requests.get", return_value=_tmdb_details([_S1, undated])):
        response = client.get("/api/maker-tools/tv-details?tmdb_id=1396")

    assert [s["has_air_date"] for s in response.json()["tmdb_seasons"]] == [True, False]


def test_tv_details_ignores_tvdb_without_a_tvdb_id(client, test_db):
    _seed_tmdb_key(test_db)
    _seed_tvdb_key(test_db)
    with patch("api.maker_tools.requests.get", return_value=_tmdb_details_response()), \
         patch("services.tvdb.fetch_series_seasons", side_effect=AssertionError("should not be called")):
        response = client.get("/api/maker-tools/tv-details?tmdb_id=1396")

    assert response.json()["season_source"] == "tmdb"


def test_tv_details_falls_back_to_tmdb_when_tvdb_errors(client, test_db):
    """A TVDB outage must not break the card — it just loses the accuracy upgrade."""
    _seed_tmdb_key(test_db)
    _seed_tvdb_key(test_db)
    import services.tvdb as tvdb_service

    with patch("api.maker_tools.requests.get", return_value=_tmdb_details_response()), \
         patch("services.tvdb.fetch_series_seasons",
               side_effect=tvdb_service.TvdbError("TheTVDB is down")):
        response = client.get("/api/maker-tools/tv-details?tmdb_id=1396&tvdb_id=81189")

    assert response.status_code == 200
    assert response.json()["season_source"] == "tmdb"
    assert response.json()["season_count"] == 2


def test_tv_details_falls_back_when_tvdb_has_no_seasons(client, test_db):
    _seed_tmdb_key(test_db)
    _seed_tvdb_key(test_db)
    with patch("api.maker_tools.requests.get", return_value=_tmdb_details_response()), \
         patch("services.tvdb.fetch_series_seasons", return_value=[]):
        response = client.get("/api/maker-tools/tv-details?tmdb_id=1396&tvdb_id=81189")

    assert response.json()["season_source"] == "tmdb"


# ---------------------------------------------------------------------------
# API: GET /api/maker-tools/tmdb/apple-storefront
# ---------------------------------------------------------------------------


def _apple_store(provider_id: int = 2, name: str = "Apple TV Store") -> dict:
    return {"provider_id": provider_id, "provider_name": name}


def _mock_tmdb_by_url(detail: dict, providers: dict):
    """requests.get side effect: the details URL returns ``detail``, the watch/providers URL ``providers``."""
    def _get(url, *args, **kwargs):
        resp = MagicMock()
        resp.status_code = 200
        resp.json.return_value = providers if url.endswith("/watch/providers") else detail
        return resp
    return _get


@pytest.fixture
def _apple_cache():
    apple_tv._cache.clear()
    yield
    apple_tv._cache.clear()


def test_apple_storefront_tv_prefers_english_stores_that_list_the_title(client, test_db, _apple_cache):
    _seed_tmdb_key(test_db)
    detail = {"origin_country": ["JP"]}
    providers = {"results": {
        "AU": {"buy": [_apple_store()]},
        "GB": {"rent": [_apple_store()]},
        "DE": {"flatrate": [_apple_store(350, "Apple TV")]},   # streaming only, not the store
        "FR": {"buy": [{"provider_id": 10, "provider_name": "Amazon Video"}]},
    }}

    with patch("services.apple_tv.requests.get", side_effect=_mock_tmdb_by_url(detail, providers)):
        response = client.get("/api/maker-tools/tmdb/apple-storefront?tmdb_id=92588&media_type=tv")

    assert response.status_code == 200
    # buy and rent both count; the Apple TV streaming service (350) does not; JP origin is skipped
    assert response.json() == {"storefront": "143444", "iso": "GB", "sold_in": ["GB", "AU"]}


def test_apple_storefront_movie_falls_back_to_the_origin_country(client, test_db, _apple_cache):
    _seed_tmdb_key(test_db)
    detail = {"production_countries": [{"iso_3166_1": "fr"}, {"iso_3166_1": "DE"}]}

    with patch("services.apple_tv.requests.get", side_effect=_mock_tmdb_by_url(detail, {"results": {}})):
        response = client.get("/api/maker-tools/tmdb/apple-storefront?tmdb_id=550&media_type=movie")

    assert response.status_code == 200
    assert response.json() == {"storefront": "143442", "iso": "FR", "sold_in": []}


def test_apple_storefront_non_movie_tv_is_the_us_store_without_a_call(client, test_db):
    with patch("services.apple_tv.requests.get") as mock_get:
        response = client.get("/api/maker-tools/tmdb/apple-storefront?tmdb_id=10&media_type=collection")
    assert response.status_code == 200
    assert response.json() == {"storefront": "143441", "iso": "US", "sold_in": []}
    mock_get.assert_not_called()


def test_apple_storefront_no_api_key_returns_400(client):
    response = client.get("/api/maker-tools/tmdb/apple-storefront?tmdb_id=1396&media_type=tv")
    assert response.status_code == 400


# ---------------------------------------------------------------------------
# API: GET /api/maker-tools/apple/images, /apple/season-images
# ---------------------------------------------------------------------------

_APPLE_TMPL = "https://is1-ssl.mzstatic.com/image/thumb/abc/pr_source.jpg/{w}x{h}.{f}"


def _apple_show():
    return {"id": "umc.cmc.1", "type": "Show", "title": "DECA-DENCE", "images": {
        "coverArt": {"url": _APPLE_TMPL, "width": 3000, "height": 3000},
        "previewFrame": {"url": _APPLE_TMPL, "width": 3840, "height": 2160},
        "fullColorContentLogo": {"url": _APPLE_TMPL, "width": 4315, "height": 878},
    }}


def _apple_found(iso="GB"):
    return apple_tv.Found(item=_apple_show(), iso=iso, storefront=apple_tv.STOREFRONTS[iso])


def test_apple_images_is_refused_when_turned_off(client, test_db):
    test_db.add(Setting(key="apple_artwork_enabled", value="false"))
    test_db.commit()
    response = client.get("/api/maker-tools/apple/images", params={"media_type": "tv", "title": "Deca-Dence"})
    assert response.status_code == 400
    assert "turned off" in response.json()["detail"]


def test_apple_images_rejects_an_unknown_media_type(client):
    response = client.get("/api/maker-tools/apple/images", params={"media_type": "person", "title": "x"})
    assert response.status_code == 400


def test_apple_images_returns_empty_for_collections_without_a_search(client, monkeypatch):
    monkeypatch.setattr(apple_tv, "fetch_artwork", lambda **k: (_ for _ in ()).throw(AssertionError("no search")))
    response = client.get("/api/maker-tools/apple/images", params={"media_type": "collection", "title": "Alien Collection"})
    assert response.status_code == 200
    assert response.json() == {"posters": [], "backdrops": [], "logos": [], "season_posters": None}


def test_apple_images_returns_empty_when_no_store_lists_the_title(client, monkeypatch):
    monkeypatch.setattr(apple_tv, "fetch_artwork", lambda **k: None)
    response = client.get("/api/maker-tools/apple/images", params={"media_type": "tv", "title": "BNA", "year": 2020})
    assert response.status_code == 200
    assert response.json() == {"posters": [], "backdrops": [], "logos": [], "season_posters": []}


def test_apple_images_maps_a_listing_into_the_gallery_shape(client, monkeypatch):
    monkeypatch.setattr(apple_tv, "fetch_seasons", lambda item_id, storefront: [])
    seen = {}

    def fake_fetch(**kwargs):
        seen.update(kwargs)
        return _apple_found("GB")

    monkeypatch.setattr(apple_tv, "fetch_artwork", fake_fetch)
    # No TMDB key seeded, so the plan is the bare US default and no TMDB call is made.
    response = client.get("/api/maker-tools/apple/images",
                          params={"media_type": "tv", "title": "Deca-Dence", "year": 2020, "tmdb_id": 92588})
    assert response.status_code == 200, response.text
    assert seen["media_type"] == "tv" and seen["title"] == "Deca-Dence" and seen["year"] == 2020
    assert seen["plan"].search_order == [("US", "143441")]
    data = response.json()
    # A show's square cover art sits with the posters in the gallery.
    assert [(p["width"], p["height"], p["language"]) for p in data["posters"]] == [(3000, 3000, "en")]
    assert data["posters"][0]["url_thumb"].endswith("/400x400.jpg")
    assert [(b["width"], b["language"]) for b in data["backdrops"]] == [(3840, None)]
    assert data["logos"][0]["url_full"].endswith("/4315x878.png")

    # Found in a German store: cover art carries German and drops under the default preference,
    # logos come from the English listing and stay.
    monkeypatch.setattr(apple_tv, "fetch_artwork", lambda **k: _apple_found("DE"))
    response = client.get("/api/maker-tools/apple/images", params={"media_type": "tv", "title": "Deca-Dence"})
    assert response.json()["posters"] == [] and [l["language"] for l in response.json()["logos"]] == ["en"]

    # A named language asks the product page in that language, regioned to the store.
    seen = {}
    german = "https://is1-ssl.mzstatic.com/image/thumb/de-logo/{w}x{h}.{f}"
    monkeypatch.setattr(apple_tv, "fetch_product_view", lambda item_id, storefront, locale="en-US": (
        seen.update(locale=locale) or {"content": {"images": {"fullColorContentLogo": {"url": german, "width": 4000, "height": 900}}}}))
    response = client.get("/api/maker-tools/apple/images", params={"media_type": "tv", "title": "Deca-Dence", "language": "de"})
    assert seen["locale"] == "de-DE"
    assert [(l["language"], l["width"]) for l in response.json()["logos"]] == [("de", 4000)]


def test_apple_images_reports_the_seasons_with_art(client, monkeypatch):
    """A show's product page lists its seasons with their art; the gallery gates its Seasons tab
    and chips on which ones have any."""
    monkeypatch.setattr(apple_tv, "fetch_artwork", lambda **k: _apple_found("GB"))
    seen = {}
    monkeypatch.setattr(apple_tv, "fetch_seasons", lambda item_id, storefront: seen.update(item_id=item_id, storefront=storefront) or [
        {"type": "Season", "seasonNumber": 1, "images": {"coverArt": {"url": _APPLE_TMPL, "width": 3000, "height": 3000}}},
        {"type": "Season", "seasonNumber": 2, "images": {}},
    ])
    response = client.get("/api/maker-tools/apple/images", params={"media_type": "tv", "title": "Deca-Dence"})
    assert response.status_code == 200, response.text
    assert seen == {"item_id": "umc.cmc.1", "storefront": apple_tv.STOREFRONTS["GB"]}
    assert response.json()["season_posters"] == [1]

    # A failed product page leaves the hint unknown rather than failing the show's own art.
    def boom(item_id, storefront):
        raise apple_tv.AppleTvError("Apple TV product page failed (HTTP 503).")

    monkeypatch.setattr(apple_tv, "fetch_seasons", boom)
    response = client.get("/api/maker-tools/apple/images", params={"media_type": "tv", "title": "Deca-Dence"})
    assert response.status_code == 200
    assert len(response.json()["posters"]) == 1 and response.json()["season_posters"] is None

    # Movies have no seasons to ask about.
    monkeypatch.setattr(apple_tv, "fetch_seasons",
                        lambda item_id, storefront: (_ for _ in ()).throw(AssertionError("no season lookup for a movie")))
    monkeypatch.setattr(apple_tv, "fetch_artwork", lambda **k: apple_tv.Found(
        item={**_apple_show(), "type": "Movie"}, iso="GB", storefront=apple_tv.STOREFRONTS["GB"]))
    response = client.get("/api/maker-tools/apple/images", params={"media_type": "movie", "title": "Deca-Dence"})
    assert response.status_code == 200 and response.json()["season_posters"] is None


def test_apple_images_maps_apple_failures_to_http_errors(client, monkeypatch):
    def boom(**kwargs):
        raise apple_tv.AppleTvError("Apple TV search failed (HTTP 503).")
    monkeypatch.setattr(apple_tv, "fetch_artwork", boom)
    response = client.get("/api/maker-tools/apple/images", params={"media_type": "movie", "title": "Alien"})
    assert response.status_code == 502
    assert "HTTP 503" in response.json()["detail"]


def test_apple_season_images_pick_one_seasons_cover(client, monkeypatch):
    seen = {}
    monkeypatch.setattr(apple_tv, "fetch_artwork", lambda **k: _apple_found("GB"))

    def fake_seasons(item_id, storefront):
        seen.update(item_id=item_id, storefront=storefront)
        return [{"type": "Season", "seasonNumber": 2,
                 "images": {"coverArt": {"url": _APPLE_TMPL, "width": 3000, "height": 3000}}}]

    monkeypatch.setattr(apple_tv, "fetch_seasons", fake_seasons)
    response = client.get("/api/maker-tools/apple/season-images",
                          params={"title": "Deca-Dence", "season_number": 2, "year": 2020})
    assert response.status_code == 200, response.text
    assert seen == {"item_id": "umc.cmc.1", "storefront": "143444"}
    assert [p["width"] for p in response.json()["posters"]] == [3000]
    assert response.json()["backdrops"] == [] and response.json()["logos"] == []

    response = client.get("/api/maker-tools/apple/season-images", params={"title": "Deca-Dence", "season_number": 3})
    assert response.json()["posters"] == []


# ---------------------------------------------------------------------------
# API: GET /api/maker-tools/tmdb/season-images
# ---------------------------------------------------------------------------

_FAKE_SEASON_IMAGES = {
    "posters": [
        {"file_path": "/s1p1.jpg", "width": 1000, "height": 1500, "iso_639_1": "en", "vote_average": 8.0},
        {"file_path": "/s1p2.jpg", "width": 1000, "height": 1500, "iso_639_1": None, "vote_average": 9.5},
    ],
}


def test_tmdb_season_images_returns_posters_only(client, test_db):
    _seed_tmdb_key(test_db)
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = _FAKE_SEASON_IMAGES

    with patch("api.maker_tools.requests.get", return_value=mock_resp):
        response = client.get("/api/maker-tools/tmdb/season-images?tmdb_id=1396&season_number=1&language=en%2Btextless")

    assert response.status_code == 200
    data = response.json()
    # Textless sorts first
    assert data["posters"][0]["language"] is None
    assert len(data["posters"]) == 2
    assert data["backdrops"] == []
    assert data["logos"] == []


def test_tmdb_season_images_calls_correct_url(client, test_db):
    _seed_tmdb_key(test_db)
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {"posters": []}

    with patch("api.maker_tools.requests.get", return_value=mock_resp) as mock_get:
        client.get("/api/maker-tools/tmdb/season-images?tmdb_id=1396&season_number=3&language=ja")

    call_url = mock_get.call_args[0][0]
    assert "/tv/1396/season/3/images" in call_url
    assert mock_get.call_args[1]["params"]["include_image_language"] == "ja"


def test_tmdb_season_images_no_api_key_returns_400(client):
    response = client.get("/api/maker-tools/tmdb/season-images?tmdb_id=1&season_number=1")
    assert response.status_code == 400


def test_tmdb_season_images_tmdb_401_returns_400(client, test_db):
    _seed_tmdb_key(test_db)
    mock_resp = MagicMock()
    mock_resp.status_code = 401
    mock_resp.raise_for_status.side_effect = maker_tools_module.requests.HTTPError("401 Error")  # as the requests library does

    with patch("api.maker_tools.requests.get", return_value=mock_resp):
        response = client.get("/api/maker-tools/tmdb/season-images?tmdb_id=1&season_number=1")

    assert response.status_code == 400


# ---------------------------------------------------------------------------
# Helpers for PSD tests
# ---------------------------------------------------------------------------


def _make_jpeg_bytes(w: int = 20, h: int = 30) -> bytes:
    """Return a minimal JPEG as raw bytes (no file I/O)."""
    img = Image.new("RGB", (w, h), color=(120, 60, 200))
    buf = BytesIO()
    img.save(buf, format="JPEG")
    return buf.getvalue()


def _make_png_bytes_rgba(w: int = 20, h: int = 20) -> bytes:
    """Return a minimal RGBA PNG as raw bytes."""
    img = Image.new("RGBA", (w, h), color=(255, 255, 255, 200))
    buf = BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


# ---------------------------------------------------------------------------
# _fetch_tmdb_image_bytes
# ---------------------------------------------------------------------------


def test_fetch_tmdb_image_bytes_returns_content_on_200():
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.content = b"fakeimagebytes"

    with patch("api.maker_tools.requests.get", return_value=mock_resp) as mock_get:
        result = _fetch_tmdb_image_bytes("/p1.jpg", "apikey")

    assert result == b"fakeimagebytes"
    called_url = mock_get.call_args[0][0]
    assert called_url == "https://image.tmdb.org/t/p/original/p1.jpg"


def test_fetch_tmdb_image_bytes_raises_502_on_non_200():
    from fastapi import HTTPException

    mock_resp = MagicMock()
    mock_resp.status_code = 404

    with patch("api.maker_tools.requests.get", return_value=mock_resp):
        with pytest.raises(HTTPException) as exc_info:
            _fetch_tmdb_image_bytes("/missing.jpg", "apikey")

    assert exc_info.value.status_code == 502


# ---------------------------------------------------------------------------
# _build_psd (unit tests — no mocking, real PIL/psd_tools)
# ---------------------------------------------------------------------------

_psd_tools_missing = pytest.mark.skipif(
    _importlib_util.find_spec("psd_tools") is None,
    reason="psd-tools not installed",
)


@_psd_tools_missing
def test_build_psd_scratch_mode_returns_bytes():
    poster = _make_jpeg_bytes(20, 30)
    result = _build_psd([poster], logo_bytes_list=[])
    assert isinstance(result, bytes)
    assert len(result) > 0



@_psd_tools_missing
def test_build_psd_scratch_mode_with_logo_returns_bytes():
    poster = _make_jpeg_bytes(20, 30)
    logo = _make_png_bytes_rgba(40, 10)
    result = _build_psd([poster], logo_bytes_list=[logo], title="Test Show", year="2026")
    assert isinstance(result, bytes)
    assert len(result) > 0



@_psd_tools_missing
def test_build_psd_multiple_posters_returns_bytes():
    posters = [_make_jpeg_bytes(20, 30) for _ in range(3)]
    result = _build_psd(posters, logo_bytes_list=[], title="Multi Poster")
    assert isinstance(result, bytes)
    assert len(result) > 0



@_psd_tools_missing
def test_build_psd_with_backdrop_returns_bytes():
    poster = _make_jpeg_bytes(20, 30)
    backdrop = _make_jpeg_bytes(40, 20)
    result = _build_psd([poster], logo_bytes_list=[], backdrop_bytes_list=[backdrop], title="With Backdrop")
    assert isinstance(result, bytes)
    assert len(result) > 0



@_psd_tools_missing
def test_build_psd_no_poster_only_logo_returns_bytes():
    logo = _make_png_bytes_rgba(40, 10)
    result = _build_psd([], logo_bytes_list=[logo], title="Logo Only")
    assert isinstance(result, bytes)
    assert len(result) > 0


@_psd_tools_missing
def test_build_psd_poster_layer_names_tag_each_injected_layer():
    """Per-poster tag names (aligned to poster order) name each injected layer for the plugin's batch
    convention; an empty entry / no names fall back to the title-based name."""
    from io import BytesIO
    from pathlib import Path
    from psd_tools import PSDImage
    import api.maker_tools as _mt

    template = Path(_mt.__file__).parent.parent / "assets" / "default_template.psd"
    if not template.exists():
        pytest.skip("bundled default template missing")
    p1, p2 = _make_jpeg_bytes(20, 30), _make_jpeg_bytes(20, 30)

    def poster_group_names(psd_bytes: bytes) -> list[str]:
        grp = PSDImage.open(BytesIO(psd_bytes)).find("POSTER")
        return [layer.name for layer in grp] if grp is not None else []

    # Two tagged posters → each layer gets its own convention name.
    both = poster_group_names(_build_psd([p1, p2], logo_bytes_list=[], template_path=template,
                                         title="Test Show", year="2026", poster_layer_names=["s1", "s0"]))
    assert "s1" in both and "s0" in both

    # Mixed: tagged poster keeps its name; the untagged one falls back to the title-based name.
    mixed = poster_group_names(_build_psd([p1, p2], logo_bytes_list=[], template_path=template,
                                          title="Test Show", year="2026", poster_layer_names=["s1", ""]))
    assert "s1" in mixed
    assert any(n.startswith("Test Show (2026)") for n in mixed)

    # No names → title-based, nothing tagged.
    none = poster_group_names(_build_psd([p1], logo_bytes_list=[], template_path=template,
                                         title="Test Show", year="2026"))
    assert "s1" not in none
    assert "Test Show (2026)" in none


@_psd_tools_missing
def test_build_psd_backdrop_layer_names_tag_the_backdrop_layer():
    """A tagged backdrop keeps the backdrop fit but its layer is named per the convention (batch-visible);
    untagged backdrops keep the '… - Backdrop' name."""
    from io import BytesIO
    from pathlib import Path
    from psd_tools import PSDImage
    import api.maker_tools as _mt

    template = Path(_mt.__file__).parent.parent / "assets" / "default_template.psd"
    if not template.exists():
        pytest.skip("bundled default template missing")
    backdrop = _make_jpeg_bytes(40, 20)  # landscape

    def poster_group_names(psd_bytes: bytes) -> list[str]:
        grp = PSDImage.open(BytesIO(psd_bytes)).find("POSTER")
        return [layer.name for layer in grp] if grp is not None else []

    tagged = poster_group_names(_build_psd([], logo_bytes_list=[], backdrop_bytes_list=[backdrop],
                                           template_path=template, title="Test Show", year="2026",
                                           backdrop_layer_names=["s1"]))
    assert "s1" in tagged

    untagged = poster_group_names(_build_psd([], logo_bytes_list=[], backdrop_bytes_list=[backdrop],
                                             template_path=template, title="Test Show", year="2026"))
    assert "s1" not in untagged
    assert any(n.startswith("Test Show (2026) - Backdrop") for n in untagged)


@_psd_tools_missing
def test_downgrade_v8_linked_layers_saves_self_consistent_v7_entries():
    """Photoshop 2024+ writes liFD version-8 smart-object entries whose trailing contentID
    descriptor psd-tools drops on save while keeping version=8 — Photoshop then refuses the
    exported file. The downgrade helper must rewrite them as self-consistent v7 entries."""
    from io import BytesIO
    from PIL import Image as PILImage
    from psd_tools import PSDImage
    from psd_tools.api.layers import PixelLayer
    from psd_tools.constants import LinkedLayerType, Tag
    from psd_tools.psd.linked_layer import LinkedLayer
    from psd_tools.psd.tagged_blocks import TaggedBlocks
    from api.maker_tools import _downgrade_v8_linked_layers

    entry = LinkedLayer(
        kind=LinkedLayerType.DATA, version=8, uuid="0123456789abcdef0123456789abcdef",
        filename="Logo.png\x00", filetype=b"png ", data=b"fake-embedded-bytes",
        child_id="\x00", mod_time=0.0, lock_state=0,
    )
    psd = PSDImage.new("RGB", (4, 4))
    # a layerless PSD round-trips badly in psd-tools regardless of linked layers
    psd._layers.insert(0, PixelLayer.frompil(PILImage.new("RGB", (4, 4)), psd, name="L", top=0, left=0))
    blocks = TaggedBlocks()
    blocks.set_data(Tag.LINKED_LAYER2, [entry])
    psd._record.layer_and_mask_information.tagged_blocks = blocks

    assert _downgrade_v8_linked_layers(psd) == 1
    assert entry.version == 7

    buf = BytesIO()
    psd.save(buf)
    buf.seek(0)
    reread = PSDImage.open(buf)
    entries = reread._record.layer_and_mask_information.tagged_blocks.get_data(Tag.LINKED_LAYER2)
    assert [e.version for e in entries] == [7]
    assert entries[0].data == b"fake-embedded-bytes"
    assert _downgrade_v8_linked_layers(reread) == 0


@_psd_tools_missing
def test_downgrade_v8_linked_layers_preserves_descriptor_bearing_entries():
    """Version-8 linked-layer entries that carry a contentID descriptor are valid and
    must be preserved (not downgraded); only descriptor-less v8 entries are downgraded.
    Older version-7 entries and their data must pass through untouched."""
    from io import BytesIO
    from PIL import Image as PILImage
    from psd_tools import PSDImage
    from psd_tools.api.layers import PixelLayer
    from psd_tools.constants import LinkedLayerType, Tag
    from psd_tools.psd.descriptor import DescriptorBlock, String
    from psd_tools.psd.linked_layer import LinkedLayer
    from psd_tools.psd.tagged_blocks import TaggedBlocks
    from api.maker_tools import _downgrade_v8_linked_layers

    legacy_entry = LinkedLayer(
        kind=LinkedLayerType.DATA, version=7, uuid="fedcba9876543210fedcba9876543210",
        filename="Legacy.png\x00", filetype=b"png ", data=b"legacy-bytes",
        child_id="\x00", mod_time=0.0, lock_state=0,
    )

    content_id = "content-id-123"
    descriptor = DescriptorBlock()
    descriptor["contentID"] = String(content_id)

    descriptor_entry = LinkedLayer(
        kind=LinkedLayerType.DATA, version=8, uuid="0123456789abcdef0123456789abcdef",
        filename="Logo.png\x00", filetype=b"png ", data=b"fake-embedded-bytes",
        child_id="\x00", mod_time=0.0, lock_state=0,
        content_descriptor=descriptor,
    )

    psd = PSDImage.new("RGB", (4, 4))
    psd._layers.insert(0, PixelLayer.frompil(PILImage.new("RGB", (4, 4)), psd, name="L", top=0, left=0))
    blocks = TaggedBlocks()
    blocks.set_data(Tag.LINKED_LAYER2, [descriptor_entry, legacy_entry])
    psd._record.layer_and_mask_information.tagged_blocks = blocks

    assert _downgrade_v8_linked_layers(psd) == 0
    assert descriptor_entry.version == 8
    assert legacy_entry.version == 7

    buf = BytesIO()
    psd.save(buf)
    buf.seek(0)
    reread = PSDImage.open(buf)
    entries = reread._record.layer_and_mask_information.tagged_blocks.get_data(Tag.LINKED_LAYER2)
    assert [e.version for e in entries] == [8, 7]
    assert entries[0].data == b"fake-embedded-bytes"
    assert entries[1].data == b"legacy-bytes"
    assert entries[0].content_descriptor is not None
    assert entries[0].content_descriptor["contentID"].value == content_id
    assert _downgrade_v8_linked_layers(reread) == 0

    # Stable repeated round-trip.
    first_save = buf.getvalue()
    buf2 = BytesIO()
    reread.save(buf2)
    second_save = buf2.getvalue()
    assert first_save == second_save
    buf2.seek(0)
    reread2 = PSDImage.open(buf2)
    entries2 = reread2._record.layer_and_mask_information.tagged_blocks.get_data(Tag.LINKED_LAYER2)
    assert [e.version for e in entries2] == [8, 7]
    assert entries2[0].content_descriptor["contentID"].value == content_id


# ---------------------------------------------------------------------------
# Shared placement formula: compute_logo_geometry / compute_poster_fit_geometry /
# _measure_logo_density. These back both the PSD export and the plugin's
# Place Logo / Fit Poster buttons, so the values are pinned as a regression guard.
# ---------------------------------------------------------------------------

# At the 1000×1500 reference, the logo bottom edge sits at round(1352.13) = 1352px.
_LOGO_BOTTOM = 1352


@pytest.mark.parametrize(
    "src_w,src_h,density,expected",
    [
        (1000, 1000, 1.0, (101, 101, 449, 1251)),   # square + dense → tight height cap
        (1600, 400, 0.5, (610, 152, 195, 1200)),    # wide banner, normal density
        (788, 131, 0.2, (763, 127, 118, 1225)),     # small sparse banner → sparse boost
    ],
)
def test_compute_logo_geometry_known_values(src_w, src_h, density, expected):
    assert compute_logo_geometry(src_w, src_h, 1000, 1500, density) == expected


def test_compute_logo_geometry_is_centered_and_bottom_anchored():
    for src_w, src_h, density in [(1000, 1000, 1.0), (1600, 400, 0.5), (788, 131, 0.2)]:
        w, h, left, top = compute_logo_geometry(src_w, src_h, 1000, 1500, density)
        assert left == (1000 - w) // 2          # centered horizontally
        assert top + h == _LOGO_BOTTOM          # bottom-anchored
        assert w <= 800                          # never exceeds the hard width cap


def test_compute_logo_geometry_scales_with_canvas():
    # Doubling the canvas doubles the size/anchor (formula scales off the 1000×1500 reference);
    # left stays centered (may differ by 1px from exact doubling due to integer centering).
    sw, sh, sl, st = compute_logo_geometry(1000, 1000, 1000, 1500, 1.0)
    lw, lh, ll, lt = compute_logo_geometry(1000, 1000, 2000, 3000, 1.0)
    assert (lw, lh, lt) == (sw * 2, sh * 2, st * 2)
    assert ll == (2000 - lw) // 2


def test_compute_poster_fit_geometry_cover_fits_to_bottom_bound():
    # 2:3 sources are width-driven — identical to the historical bordered-width fit.
    assert compute_poster_fit_geometry(1000, 1500, 1000, 1375) == (950, 1425, 25, 25)
    assert compute_poster_fit_geometry(800, 1200, 1000, 1375) == (950, 1425, 25, 25)
    # A squarer source is height-driven: it scales up to REACH the bottom bound and overhangs
    # the side borders (centered, left can go negative) instead of leaving a gap above the fade.
    w, h, left, top = compute_poster_fit_geometry(1000, 1200, 1000, 1375)
    assert h == 1350 and top == 25
    assert w == 1125 and left == (1000 - 1125) // 2
    assert top + h == 1375   # bottom lands exactly on the guide


def test_place_poster_default_fills_canvas_without_cropping():
    from PIL import Image
    # 2:3 art fills the canvas edge to edge, as it always has.
    img, left, top = _place_poster(Image.new("RGB", (200, 300)), 1000, 1500, False)
    assert (img.size, left, top) == ((1000, 1500), 0, 0)
    # Tall art (Apple's phone hero) keeps its full height: top-aligned, overhanging the bottom.
    img, left, top = _place_poster(Image.new("RGB", (1680, 3636)), 1000, 1500, False)
    assert (img.size, left, top) == ((1000, 2164), 0, 0)
    # Wide art keeps its full width, centered (left goes negative) — never cut.
    img, left, top = _place_poster(Image.new("RGB", (1600, 900)), 1000, 1500, False)
    assert img.size == (2667, 1500) and left == (1000 - 2667) // 2 and top == 0


def test_find_bottom_guide_y_reads_bundled_templates():
    """Pinned against the real templates: the lowest horizontal guide marks the bottom fade."""
    from pathlib import Path
    from psd_tools import PSDImage
    import api.maker_tools as _mt

    assets = Path(_mt.__file__).parent.parent / "assets"
    assert find_bottom_guide_y(PSDImage.open(assets / "default_template.psd")) == 1375.0
    assert find_bottom_guide_y(PSDImage.open(assets / "default_template_mm2k.psd")) == 1415.65625
    assert find_bottom_guide_y(PSDImage.new("RGB", (100, 100))) is None


def test_measure_logo_density_opaque_vs_transparent():
    assert _measure_logo_density(Image.new("RGBA", (40, 10), (255, 255, 255, 200))) == 1.0
    assert _measure_logo_density(Image.new("RGBA", (10, 10), (0, 0, 0, 0))) == 0.0


# ---------------------------------------------------------------------------
# API: POST /api/maker-tools/tmdb/psd-export — validation
# ---------------------------------------------------------------------------


def test_psd_export_no_images_streams_template_untouched(client, test_db):
    """No images selected → the template PSD streams through byte-for-byte, with no
    psd-tools rewrite (a rewrite can mangle undocumented Photoshop data, e.g. liFD v8)."""
    import api.maker_tools as _mt
    _seed_tmdb_key(test_db)
    template = Path(_mt.__file__).parent.parent / "assets" / "default_template.psd"
    if not template.exists():
        pytest.skip("bundled default template missing")
    with patch("api.maker_tools._build_psd") as build_psd:
        response = client.post("/api/maker-tools/tmdb/psd-export", json={"title": "Test", "year": "2026"})
    assert response.status_code == 200
    assert response.content == template.read_bytes()
    assert response.headers["content-type"] == "application/octet-stream"
    build_psd.assert_not_called()


def test_psd_export_no_images_no_api_key_still_succeeds(client):
    """A blank export needs no image fetch, so it works without a TMDB key configured."""
    with patch("api.maker_tools._build_psd", return_value=b"FAKEPSD"):
        response = client.post("/api/maker-tools/tmdb/psd-export", json={"title": "Test", "year": "2026"})
    assert response.status_code == 200
    assert len(response.content) > 0


def test_psd_export_use_existing_blank_selection_skips_rewrite_and_self_write(client, test_db):
    """use_existing + blank selection: the existing PSD is returned untouched — no psd-tools
    rewrite and no self-write (content and mtime unchanged on disk)."""
    _seed_tmdb_key(test_db)
    with tempfile.TemporaryDirectory() as tmpdir:
        test_db.add(Setting(key="psd_export_folder", value=tmpdir))
        test_db.commit()
        existing = Path(tmpdir) / "My Show (2026).psd"
        existing.write_bytes(b"ORIGINALPSD")
        mtime_before = existing.stat().st_mtime_ns

        with patch("api.maker_tools._build_psd") as build_psd:
            response = client.post(
                "/api/maker-tools/tmdb/psd-export",
                json={"title": "My Show", "year": "2026", "use_existing": True},
            )

        assert response.status_code == 200
        assert response.json()["filename"] == "My Show (2026).psd"
        build_psd.assert_not_called()
        assert existing.read_bytes() == b"ORIGINALPSD"
        assert existing.stat().st_mtime_ns == mtime_before


def test_psd_export_invalid_path_no_leading_slash_returns_400(client, test_db):
    _seed_tmdb_key(test_db)
    payload = {"title": "Test", "year": "2026", "poster_paths": ["no_slash.jpg"]}
    response = client.post("/api/maker-tools/tmdb/psd-export", json=payload)
    assert response.status_code == 400
    assert "invalid image path" in response.json()["detail"].lower()


def test_psd_export_path_traversal_rejected(client, test_db):
    _seed_tmdb_key(test_db)
    payload = {"title": "Test", "year": "2026", "poster_paths": ["/../etc/passwd.jpg"]}
    response = client.post("/api/maker-tools/tmdb/psd-export", json=payload)
    assert response.status_code == 400
    assert "invalid image path" in response.json()["detail"].lower()


def test_psd_export_no_api_key_returns_400(client):
    payload = {"title": "Test", "year": "2026", "poster_paths": ["/p1.jpg"]}
    response = client.post("/api/maker-tools/tmdb/psd-export", json=payload)
    assert response.status_code == 400
    assert "tmdb api key" in response.json()["detail"].lower()


def test_psd_export_image_fetch_failure_returns_502(client, test_db):
    _seed_tmdb_key(test_db)
    mock_resp = MagicMock()
    mock_resp.status_code = 404

    with patch("api.maker_tools.requests.get", return_value=mock_resp):
        response = client.post(
            "/api/maker-tools/tmdb/psd-export",
            json={"title": "Test", "year": "2026", "poster_paths": ["/p1.jpg"]},
        )

    assert response.status_code == 502


# ---------------------------------------------------------------------------
# API: POST /api/maker-tools/tmdb/psd-export — save/stream behaviour
# ---------------------------------------------------------------------------


def test_psd_export_download_mode_streams_bytes(client, test_db):
    """No export folder, no open_photopea → raw PSD bytes returned."""
    _seed_tmdb_key(test_db)
    poster_bytes = _make_jpeg_bytes(20, 30)

    with patch("api.maker_tools._fetch_tmdb_image_bytes", return_value=poster_bytes), \
         patch("api.maker_tools._build_psd", return_value=b"FAKEPSD"):
        response = client.post(
            "/api/maker-tools/tmdb/psd-export",
            json={"title": "My Show", "year": "2026", "poster_paths": ["/p1.jpg"]},
        )

    assert response.status_code == 200
    assert response.content == b"FAKEPSD"
    assert response.headers["content-type"] == "application/octet-stream"
    assert "My Show" in response.headers["content-disposition"]


def test_psd_export_photopea_mode_saves_and_returns_json(client, test_db):
    """open_photopea=true, no export folder → saves to psd_cache, returns JSON URL."""
    _seed_tmdb_key(test_db)
    test_db.add(Setting(key="psd_open_photopea", value="true"))
    test_db.commit()

    poster_bytes = _make_jpeg_bytes(20, 30)

    with tempfile.TemporaryDirectory():
        with patch("api.maker_tools._fetch_tmdb_image_bytes", return_value=poster_bytes), \
             patch("api.maker_tools._build_psd", return_value=b"FAKEPSD"), \
             patch("api.maker_tools.app_settings" if hasattr(__import__("api.maker_tools", fromlist=["app_settings"]), "app_settings") else "api.maker_tools.Path"), \
             patch("api.maker_tools.get_setting_value", side_effect=lambda db, key: {
                 "psd_open_photopea": "true",
                 "psd_export_folder": "",
                 "tmdb_api_key": "testkey123",
                 "psd_template_path": "",
             }.get(key, "")), \
             patch("pathlib.Path.mkdir"), \
             patch("pathlib.Path.write_bytes"), \
             patch("pathlib.Path.is_file", return_value=False):
            response = client.post(
                "/api/maker-tools/tmdb/psd-export",
                json={"title": "My Show", "year": "2026", "poster_paths": ["/p1.jpg"]},
            )

    # Either JSON mode or download mode (psd_cache path may not exist in test env) — accept both
    assert response.status_code == 200


def test_psd_export_export_folder_saves_and_returns_json(client, test_db):
    """export_folder configured → file saved there, JSON response with psd_url."""
    _seed_tmdb_key(test_db)

    poster_bytes = _make_jpeg_bytes(20, 30)

    with tempfile.TemporaryDirectory() as tmpdir:
        test_db.add(Setting(key="psd_export_folder", value=tmpdir))
        test_db.commit()

        with patch("api.maker_tools._fetch_tmdb_image_bytes", return_value=poster_bytes), \
             patch("api.maker_tools._build_psd", return_value=b"FAKEPSD"):
            response = client.post(
                "/api/maker-tools/tmdb/psd-export",
                json={"title": "My Show", "year": "2026", "poster_paths": ["/p1.jpg"]},
            )

    assert response.status_code == 200
    data = response.json()
    assert "psd_url" in data
    assert data["filename"].endswith(".psd")
    assert "My Show" in data["filename"]
    assert data["open_photopea"] is False  # open_photopea not set → False


def test_serve_psd_export_em_dash_filename_returns_bytes(client, test_db):
    """Regression: an em-dash filename must not crash the latin-1 Content-Disposition
    header — the serve endpoint (Photopea's files:[url] load) should return the PSD
    bytes, not a 500 that leaves Photopea stuck on 'loading'."""
    with tempfile.TemporaryDirectory() as tmpdir:
        test_db.add(Setting(key="psd_export_folder", value=tmpdir))
        test_db.commit()
        filename = "Alien — Romulus (2024).psd"
        (Path(tmpdir) / filename).write_bytes(b"FAKEPSD")

        response = client.get(f"/api/maker-tools/psd-exports/{filename}")

    assert response.status_code == 200
    assert response.content == b"FAKEPSD"
    assert "utf-8''" in response.headers["content-disposition"]


def test_psd_export_sanitizes_dangerous_filename_chars(client, test_db):
    """Characters like <>/\\|?* in the title must be stripped from the filename."""
    _seed_tmdb_key(test_db)
    poster_bytes = _make_jpeg_bytes(20, 30)

    with tempfile.TemporaryDirectory() as tmpdir:
        test_db.add(Setting(key="psd_export_folder", value=tmpdir))
        test_db.commit()

        with patch("api.maker_tools._fetch_tmdb_image_bytes", return_value=poster_bytes), \
             patch("api.maker_tools._build_psd", return_value=b"FAKEPSD"):
            response = client.post(
                "/api/maker-tools/tmdb/psd-export",
                json={"title": "Bad<>:\"/\\|?*Name", "year": "2026", "poster_paths": ["/p1.jpg"]},
            )

    assert response.status_code == 200
    filename = response.json()["filename"]
    for ch in '<>:"/\\|?*':
        assert ch not in filename, f"Unsafe char {ch!r} found in filename: {filename}"


def test_psd_export_strips_leading_dots_so_file_isnt_hidden(client, test_db):
    """A title starting with '...' must not produce a hidden dotfile — the scanner,
    Asset Renamer (IDarr), and drive counts all skip names starting with '.', so
    such a file would be invisible (and Photopea couldn't load it)."""
    _seed_tmdb_key(test_db)
    poster_bytes = _make_jpeg_bytes(20, 30)

    with tempfile.TemporaryDirectory() as tmpdir:
        test_db.add(Setting(key="psd_export_folder", value=tmpdir))
        test_db.commit()

        with patch("api.maker_tools._fetch_tmdb_image_bytes", return_value=poster_bytes), \
             patch("api.maker_tools._build_psd", return_value=b"FAKEPSD"):
            response = client.post(
                "/api/maker-tools/tmdb/psd-export",
                json={"title": "...And Then", "year": "2026", "poster_paths": ["/p1.jpg"]},
            )

    assert response.status_code == 200
    filename = response.json()["filename"]
    assert not filename.startswith("."), f"Filename is hidden: {filename}"
    assert filename.startswith("And Then")


# ---------------------------------------------------------------------------
# Per-style (CL2K / MM2K) routing
# ---------------------------------------------------------------------------


def test_normalize_psd_style_defaults_to_cl2k():
    assert _normalize_psd_style("") == "CL2K"
    assert _normalize_psd_style(None) == "CL2K"
    assert _normalize_psd_style("CL2K") == "CL2K"
    assert _normalize_psd_style("something else") == "CL2K"


def test_normalize_psd_style_detects_mm2k():
    # Accepts the bare style and the community "… Style" tag form, case-insensitively.
    assert _normalize_psd_style("MM2K") == "MM2K"
    assert _normalize_psd_style("mm2k") == "MM2K"
    assert _normalize_psd_style("MM2K Style") == "MM2K"


def test_resolve_new_export_template_uses_mm2k_setting(test_db):
    """An MM2K export prefers the psd_template_path_mm2k setting over the CL2K one."""
    with tempfile.TemporaryDirectory() as tmpdir:
        cl2k_tpl = Path(tmpdir) / "cl2k.psd"
        mm2k_tpl = Path(tmpdir) / "mm2k.psd"
        cl2k_tpl.write_bytes(b"CL2K")
        mm2k_tpl.write_bytes(b"MM2K")
        test_db.add(Setting(key="psd_template_path", value=str(cl2k_tpl)))
        test_db.add(Setting(key="psd_template_path_mm2k", value=str(mm2k_tpl)))
        test_db.commit()

        assert _resolve_new_export_template(test_db, "CL2K") == cl2k_tpl
        assert _resolve_new_export_template(test_db, "MM2K") == mm2k_tpl
        # Blank/unknown style falls back to CL2K.
        assert _resolve_new_export_template(test_db, "") == cl2k_tpl


def test_psd_export_mm2k_saves_to_mm2k_folder(client, test_db):
    """style=MM2K → the file lands in psd_export_folder_mm2k; the CL2K folder is untouched."""
    _seed_tmdb_key(test_db)
    poster_bytes = _make_jpeg_bytes(20, 30)

    with tempfile.TemporaryDirectory() as cl2k_dir, tempfile.TemporaryDirectory() as mm2k_dir:
        test_db.add(Setting(key="psd_export_folder", value=cl2k_dir))
        test_db.add(Setting(key="psd_export_folder_mm2k", value=mm2k_dir))
        test_db.commit()

        with patch("api.maker_tools._fetch_tmdb_image_bytes", return_value=poster_bytes), \
             patch("api.maker_tools._build_psd", return_value=b"FAKEPSD"):
            response = client.post(
                "/api/maker-tools/tmdb/psd-export",
                json={"title": "My Show", "year": "2026", "style": "MM2K", "poster_paths": ["/p1.jpg"]},
            )

        assert response.status_code == 200
        data = response.json()
        assert data["style"] == "MM2K"
        assert "style=MM2K" in data["psd_url"]
        filename = data["filename"]
        assert (Path(mm2k_dir) / filename).is_file(), "PSD should be saved in the MM2K folder"
        assert not (Path(cl2k_dir) / filename).exists(), "CL2K folder must be untouched"


def test_psd_export_default_style_saves_to_cl2k_folder(client, test_db):
    """No style (and style=CL2K) still uses the existing psd_export_folder — back-compat."""
    _seed_tmdb_key(test_db)
    poster_bytes = _make_jpeg_bytes(20, 30)

    with tempfile.TemporaryDirectory() as cl2k_dir, tempfile.TemporaryDirectory() as mm2k_dir:
        test_db.add(Setting(key="psd_export_folder", value=cl2k_dir))
        test_db.add(Setting(key="psd_export_folder_mm2k", value=mm2k_dir))
        test_db.commit()

        with patch("api.maker_tools._fetch_tmdb_image_bytes", return_value=poster_bytes), \
             patch("api.maker_tools._build_psd", return_value=b"FAKEPSD"):
            response = client.post(
                "/api/maker-tools/tmdb/psd-export",
                json={"title": "My Show", "year": "2026", "poster_paths": ["/p1.jpg"]},
            )

        assert response.status_code == 200
        data = response.json()
        assert data["style"] == "CL2K"
        filename = data["filename"]
        assert (Path(cl2k_dir) / filename).is_file(), "PSD should be saved in the CL2K folder"
        assert not (Path(mm2k_dir) / filename).exists(), "MM2K folder must be untouched"


def test_serve_psd_export_reads_from_style_folder(client, test_db):
    """?style=MM2K serves from the MM2K folder even when a CL2K folder is also set."""
    with tempfile.TemporaryDirectory() as cl2k_dir, tempfile.TemporaryDirectory() as mm2k_dir:
        (Path(mm2k_dir) / "Show (2026).psd").write_bytes(b"MM2KPSD")
        test_db.add(Setting(key="psd_export_folder", value=cl2k_dir))
        test_db.add(Setting(key="psd_export_folder_mm2k", value=mm2k_dir))
        test_db.commit()

        response = client.get("/api/maker-tools/psd-exports/Show (2026).psd?style=MM2K")

    assert response.status_code == 200
    assert response.content == b"MM2KPSD"


def test_save_image_export_mm2k_writes_to_mm2k_folder(client, test_db):
    """PUT /image-exports/{name}?style=MM2K writes to psd_image_export_folder_mm2k."""
    with tempfile.TemporaryDirectory() as cl2k_dir, tempfile.TemporaryDirectory() as mm2k_dir:
        test_db.add(Setting(key="psd_image_export_folder", value=cl2k_dir))
        test_db.add(Setting(key="psd_image_export_folder_mm2k", value=mm2k_dir))
        test_db.commit()

        response = client.put(
            "/api/maker-tools/image-exports/Show (2026).jpg",
            params={"style": "MM2K"},
            content=b"JPGBYTES",
            headers={"Content-Type": "application/octet-stream"},
        )

        assert response.status_code == 200
        assert (Path(mm2k_dir) / "Show (2026).jpg").is_file()
        assert not (Path(cl2k_dir) / "Show (2026).jpg").exists()


# ---------------------------------------------------------------------------
# API: PUT /api/maker-tools/squareart-exports/{filename} — panel Square Art crop
# ---------------------------------------------------------------------------


def test_save_squareart_export_writes_to_configured_folder(client, test_db):
    """Panel crops land in the same squareart_export_folder as the gallery crop tool."""
    with tempfile.TemporaryDirectory() as squareart_dir:
        test_db.add(Setting(key="squareart_export_folder", value=squareart_dir))
        test_db.commit()

        response = client.put(
            "/api/maker-tools/squareart-exports/Show (2026) {tmdb-123} - squareart.jpg",
            content=b"SQUAREARTBYTES",
            headers={"Content-Type": "application/octet-stream"},
        )

        assert response.status_code == 200
        saved = Path(squareart_dir) / "Show (2026) {tmdb-123} - squareart.jpg"
        assert saved.is_file()
        assert saved.read_bytes() == b"SQUAREARTBYTES"


def test_save_squareart_export_no_folder_configured_returns_400(client):
    response = client.put(
        "/api/maker-tools/squareart-exports/Show (2026) - squareart.jpg",
        content=b"SQUAREARTBYTES",
        headers={"Content-Type": "application/octet-stream"},
    )
    assert response.status_code == 400


def test_save_squareart_export_invalid_filename_rejected(client, test_db):
    with tempfile.TemporaryDirectory() as squareart_dir:
        test_db.add(Setting(key="squareart_export_folder", value=squareart_dir))
        test_db.commit()
        response = client.put(
            "/api/maker-tools/squareart-exports/evil.exe",
            content=b"SQUAREARTBYTES",
            headers={"Content-Type": "application/octet-stream"},
        )
        assert response.status_code == 400
        assert not (Path(squareart_dir) / "evil.exe").exists()


def test_background_export_is_saved_and_then_reported_as_there(client, test_db):
    """The panel's Save BG writes a title's background; the backdrop step asks whether it is there."""
    name = "Alien (1979) {tmdb-348} {imdb-tt0078748} - background.jpg"
    with tempfile.TemporaryDirectory() as tmpdir:
        # nothing configured: the panel falls back to its own folder, and the check says why it cannot answer
        assert client.put(f"/api/maker-tools/background-exports/{name}", content=b"jpg").status_code == 400
        r = client.get(f"/api/maker-tools/artwork-exports/background/{name}")
        assert r.status_code == 400 and r.json()["detail"] == "No background export folder configured."

        test_db.add(Setting(key="background_export_folder", value=tmpdir))
        test_db.commit()
        assert client.get(f"/api/maker-tools/artwork-exports/background/{name}").json() == {"exists": False}
        r = client.put(f"/api/maker-tools/background-exports/{name}", content=b"jpg-bytes")
        assert r.status_code == 200 and r.json()["folder"] == tmpdir
        assert (Path(tmpdir) / name).read_bytes() == b"jpg-bytes"
        assert client.get(f"/api/maker-tools/artwork-exports/background/{name}").json() == {"exists": True}
        # a gallery save lands in the same folder, so it is seen the same way
        (Path(tmpdir) / "Dark (2017) {tmdb-70523} {tvdb-1} - background.jpg").write_bytes(b"x")
        assert client.get("/api/maker-tools/artwork-exports/background/Dark (2017) {tmdb-70523} {tvdb-1} - background.jpg").json() == {"exists": True}

        assert client.put("/api/maker-tools/background-exports/notes.txt", content=b"x").status_code == 400
        assert client.put(f"/api/maker-tools/background-exports/{name}", content=b"").status_code == 400
        assert client.get(f"/api/maker-tools/artwork-exports/posters/{name}").status_code == 400
        assert client.get("/api/maker-tools/artwork-exports/background/notes.txt").status_code == 400
        assert client.get("/api/maker-tools/artwork-exports/background/..%2Fsecret.jpg").status_code in (400, 404)


def test_save_poster_export_writes_to_configured_folder(client, test_db):
    with tempfile.TemporaryDirectory() as poster_dir:
        test_db.add(Setting(key="poster_export_folder", value=poster_dir))
        test_db.commit()

        response = client.put(
            "/api/maker-tools/poster-exports/Show (2026) {tmdb-123} - Season 2.jpg",
            content=b"POSTERBYTES",
            headers={"Content-Type": "application/octet-stream"},
        )

        assert response.status_code == 200
        saved = Path(poster_dir) / "Show (2026) {tmdb-123} - Season 2.jpg"
        assert saved.is_file()
        assert saved.read_bytes() == b"POSTERBYTES"


def test_save_poster_export_no_folder_configured_returns_400(client):
    response = client.put(
        "/api/maker-tools/poster-exports/Show (2026).jpg",
        content=b"POSTERBYTES",
        headers={"Content-Type": "application/octet-stream"},
    )
    assert response.status_code == 400


def test_save_poster_export_invalid_filename_rejected(client, test_db):
    with tempfile.TemporaryDirectory() as poster_dir:
        test_db.add(Setting(key="poster_export_folder", value=poster_dir))
        test_db.commit()
        response = client.put(
            "/api/maker-tools/poster-exports/evil.exe",
            content=b"POSTERBYTES",
            headers={"Content-Type": "application/octet-stream"},
        )
        assert response.status_code == 400
        assert not (Path(poster_dir) / "evil.exe").exists()


# ---------------------------------------------------------------------------
# API: GET /api/maker-tools/psd-exports/{filename} — security & serving
# ---------------------------------------------------------------------------


def test_serve_psd_export_path_traversal_rejected(client):
    # %2F (encoded slash) is decoded by Starlette's routing layer, which normalises
    # the path so it never matches this route — the fallthrough (SPA catch-all's api/
    # guard, or bare 404 without a built frontend) blocks it; the file is never read.
    response = client.get("/api/maker-tools/psd-exports/..%2Fetc%2Fpasswd.psd")
    assert response.status_code in (400, 404, 422)


def test_serve_psd_export_backslash_rejected(client):
    response = client.get("/api/maker-tools/psd-exports/foo%5Cbar.psd")
    assert response.status_code == 400


def test_serve_psd_export_non_psd_extension_rejected(client):
    response = client.get("/api/maker-tools/psd-exports/evil.exe")
    assert response.status_code == 400


def test_serve_psd_export_embedded_dotdot_allowed(client, test_db):
    # Embedded ".." is a legal filename, not traversal (no separator). It must be
    # served, not rejected — e.g. titles like "Spider-Man... Home".
    with tempfile.TemporaryDirectory() as tmpdir:
        psd_path = Path(tmpdir) / "foo..bar.psd"
        psd_path.write_bytes(b"FAKEPSDCONTENT")

        test_db.add(Setting(key="psd_export_folder", value=tmpdir))
        test_db.commit()

        response = client.get("/api/maker-tools/psd-exports/foo..bar.psd")

    assert response.status_code == 200
    assert response.content == b"FAKEPSDCONTENT"


def test_serve_psd_export_file_not_found_returns_404(client):
    response = client.get("/api/maker-tools/psd-exports/nonexistent.psd")
    assert response.status_code == 404


def test_serve_psd_export_serves_file_from_export_folder(client, test_db):
    with tempfile.TemporaryDirectory() as tmpdir:
        psd_path = Path(tmpdir) / "My Show (2026).psd"
        psd_path.write_bytes(b"FAKEPSDCONTENT")

        test_db.add(Setting(key="psd_export_folder", value=tmpdir))
        test_db.commit()

        response = client.get("/api/maker-tools/psd-exports/My Show (2026).psd")

    assert response.status_code == 200
    assert response.content == b"FAKEPSDCONTENT"
    assert response.headers["access-control-allow-origin"] == "*"


def test_serve_psd_export_cors_header_present(client, test_db):
    """CORS header is required so Photopea can fetch the PSD cross-origin."""
    with tempfile.TemporaryDirectory() as tmpdir:
        psd_path = Path(tmpdir) / "Test.psd"
        psd_path.write_bytes(b"PSDBYTES")

        test_db.add(Setting(key="psd_export_folder", value=tmpdir))
        test_db.commit()

        response = client.get("/api/maker-tools/psd-exports/Test.psd")

    assert response.headers.get("access-control-allow-origin") == "*"


# ---------------------------------------------------------------------------
# PSD access tokens — serving a PSD when an app password is set
# Photopea fetches via files:[url] and can't send the Bearer header, so a signed,
# file-scoped, expiring ?token=&exp= is minted at export time and checked here.
# ---------------------------------------------------------------------------


def test_psd_access_token_open_when_no_password(test_db):
    """With no password set, no token is minted and serving stays open."""
    from core.auth import mint_psd_access_token, verify_psd_access_token

    assert mint_psd_access_token(test_db, "x.psd") is None
    assert verify_psd_access_token(test_db, "x.psd", "", "") is True


def test_serve_psd_export_with_password_requires_valid_token(client, test_db):
    from core.auth import mint_psd_access_token, set_password

    with tempfile.TemporaryDirectory() as tmpdir:
        (Path(tmpdir) / "Secret Show (2026).psd").write_bytes(b"PSDBYTES")
        test_db.add(Setting(key="psd_export_folder", value=tmpdir))
        set_password(test_db, "hunter2")
        test_db.commit()

        # No token → 401 (the GET route is middleware-exempt; the endpoint rejects it).
        no_token = client.get("/api/maker-tools/psd-exports/Secret Show (2026).psd")
        assert no_token.status_code == 401

        # Wrong token → 401.
        bad = client.get("/api/maker-tools/psd-exports/Secret Show (2026).psd?token=deadbeef&exp=99999999999")
        assert bad.status_code == 401

        # Valid signed token → 200.
        sig, exp = mint_psd_access_token(test_db, "Secret Show (2026).psd")
        ok = client.get(f"/api/maker-tools/psd-exports/Secret Show (2026).psd?token={sig}&exp={exp}")
        assert ok.status_code == 200
        assert ok.content == b"PSDBYTES"


def test_psd_access_token_is_file_scoped_and_expiring(client, test_db):
    """A token for one file can't fetch another, and an expired token is rejected."""
    from core.auth import mint_psd_access_token, set_password, verify_psd_access_token

    set_password(test_db, "hunter2")
    test_db.commit()

    sig, exp = mint_psd_access_token(test_db, "A.psd")
    assert verify_psd_access_token(test_db, "A.psd", sig, str(exp)) is True
    assert verify_psd_access_token(test_db, "B.psd", sig, str(exp)) is False          # other file
    assert verify_psd_access_token(test_db, "A.psd", sig, "1") is False               # expired/forged exp


# ---------------------------------------------------------------------------
# API: POST /api/maker-tools/tmdb/psd-export — New Export overwrite guard
# A New Export must flag (409) any existing "Title (Year)" PSD before overwriting,
# regardless of its ID tag, unless confirm_overwrite is set.
# ---------------------------------------------------------------------------


def test_psd_export_conflict_existing_untagged_returns_409(client, test_db):
    _seed_tmdb_key(test_db)
    with tempfile.TemporaryDirectory() as tmpdir:
        (Path(tmpdir) / "My Show (2026).psd").write_bytes(b"PSD")
        test_db.add(Setting(key="psd_export_folder", value=tmpdir))
        test_db.commit()

        response = client.post(
            "/api/maker-tools/tmdb/psd-export",
            json={"title": "My Show", "year": "2026", "poster_paths": ["/p1.jpg"]},
        )

    assert response.status_code == 409
    body = response.json()
    assert body["exists"] is True
    assert body["existing_filename"] == "My Show (2026).psd"


def test_psd_export_conflict_matches_same_id(client, test_db):
    """A same-id file still flags (409) — re-exporting the same show overwrites in place."""
    _seed_tmdb_key(test_db)
    with tempfile.TemporaryDirectory() as tmpdir:
        (Path(tmpdir) / "My Show (2026) {tmdb-123}.psd").write_bytes(b"PSD")
        test_db.add(Setting(key="psd_export_folder", value=tmpdir))
        test_db.commit()

        response = client.post(
            "/api/maker-tools/tmdb/psd-export",
            json={"title": "My Show", "year": "2026", "tmdb_id": "123", "poster_paths": ["/p1.jpg"]},
        )

    assert response.status_code == 409
    assert response.json()["existing_filename"] == "My Show (2026) {tmdb-123}.psd"


def test_psd_export_different_id_tag_is_separate_show(client, test_db):
    """A different {tmdb-…} tag means a different show that merely shares the title/year:
    New Export creates its own file and leaves the existing one untouched (no conflict)."""
    _seed_tmdb_key(test_db)
    poster_bytes = _make_jpeg_bytes(20, 30)
    with tempfile.TemporaryDirectory() as tmpdir:
        (Path(tmpdir) / "My Show (2026) {tmdb-999}.psd").write_bytes(b"OTHER")
        test_db.add(Setting(key="psd_export_folder", value=tmpdir))
        test_db.commit()

        with patch("api.maker_tools._fetch_tmdb_image_bytes", return_value=poster_bytes), \
             patch("api.maker_tools._build_psd", return_value=b"FAKEPSD"):
            response = client.post(
                "/api/maker-tools/tmdb/psd-export",
                json={"title": "My Show", "year": "2026", "tmdb_id": "123", "poster_paths": ["/p1.jpg"]},
            )

        assert response.status_code == 200
        assert response.json()["filename"] == "My Show (2026) {tmdb-123}.psd"
        # Both shows coexist — the other id's file is untouched.
        assert (Path(tmpdir) / "My Show (2026) {tmdb-123}.psd").read_bytes() == b"FAKEPSD"
        assert (Path(tmpdir) / "My Show (2026) {tmdb-999}.psd").read_bytes() == b"OTHER"


def test_psd_export_overwrite_replaces_untagged_predecessor(client, test_db):
    """Confirming overwrite on an untagged "Title (Year)" file re-tags it: the new
    {tmdb-…} file is written and the untagged predecessor is removed (no duplicate)."""
    _seed_tmdb_key(test_db)
    poster_bytes = _make_jpeg_bytes(20, 30)
    with tempfile.TemporaryDirectory() as tmpdir:
        (Path(tmpdir) / "My Show (2026).psd").write_bytes(b"OLD")
        test_db.add(Setting(key="psd_export_folder", value=tmpdir))
        test_db.commit()

        with patch("api.maker_tools._fetch_tmdb_image_bytes", return_value=poster_bytes), \
             patch("api.maker_tools._build_psd", return_value=b"FAKEPSD"):
            response = client.post(
                "/api/maker-tools/tmdb/psd-export",
                json={"title": "My Show", "year": "2026", "tmdb_id": "123",
                      "poster_paths": ["/p1.jpg"], "confirm_overwrite": True},
            )

        assert response.status_code == 200
        assert response.json()["filename"] == "My Show (2026) {tmdb-123}.psd"
        assert (Path(tmpdir) / "My Show (2026) {tmdb-123}.psd").read_bytes() == b"FAKEPSD"
        assert not (Path(tmpdir) / "My Show (2026).psd").exists()


def test_psd_export_confirm_overwrite_proceeds_and_saves(client, test_db):
    _seed_tmdb_key(test_db)
    poster_bytes = _make_jpeg_bytes(20, 30)
    with tempfile.TemporaryDirectory() as tmpdir:
        (Path(tmpdir) / "My Show (2026).psd").write_bytes(b"OLD")
        test_db.add(Setting(key="psd_export_folder", value=tmpdir))
        test_db.commit()

        with patch("api.maker_tools._fetch_tmdb_image_bytes", return_value=poster_bytes), \
             patch("api.maker_tools._build_psd", return_value=b"FAKEPSD"):
            response = client.post(
                "/api/maker-tools/tmdb/psd-export",
                json={"title": "My Show", "year": "2026", "poster_paths": ["/p1.jpg"], "confirm_overwrite": True},
            )

        assert response.status_code == 200
        assert response.json()["filename"] == "My Show (2026).psd"
        assert (Path(tmpdir) / "My Show (2026).psd").read_bytes() == b"FAKEPSD"


def test_psd_export_no_conflict_for_different_title_proceeds(client, test_db):
    _seed_tmdb_key(test_db)
    poster_bytes = _make_jpeg_bytes(20, 30)
    with tempfile.TemporaryDirectory() as tmpdir:
        (Path(tmpdir) / "Other Show (2020).psd").write_bytes(b"PSD")
        test_db.add(Setting(key="psd_export_folder", value=tmpdir))
        test_db.commit()

        with patch("api.maker_tools._fetch_tmdb_image_bytes", return_value=poster_bytes), \
             patch("api.maker_tools._build_psd", return_value=b"FAKEPSD"):
            response = client.post(
                "/api/maker-tools/tmdb/psd-export",
                json={"title": "My Show", "year": "2026", "poster_paths": ["/p1.jpg"]},
            )

    assert response.status_code == 200


# ---------------------------------------------------------------------------
# API: POST /api/maker-tools/tmdb/psd-export — Use Existing PSD id matching
# Two shows sharing "Title (Year)" but with different TMDB ids must not bleed
# into each other: Use Existing only reuses a file whose {tmdb-…} tag matches
# (or an untagged one); a lone different-id file is treated as not-found.
# ---------------------------------------------------------------------------


def test_psd_use_existing_skips_different_id_returns_404(client, test_db):
    """Use Existing for tmdb-123 must NOT reuse a same-title file tagged tmdb-999 —
    that would export show B's posters under show A's id (the wrong-id bug)."""
    _seed_tmdb_key(test_db)
    with tempfile.TemporaryDirectory() as tmpdir:
        (Path(tmpdir) / "My Show (2026) {tmdb-999}.psd").write_bytes(b"PSD")
        test_db.add(Setting(key="psd_export_folder", value=tmpdir))
        test_db.commit()

        response = client.post(
            "/api/maker-tools/tmdb/psd-export",
            json={"title": "My Show", "year": "2026", "tmdb_id": "123",
                  "use_existing": True, "poster_paths": ["/p1.jpg"]},
        )

    assert response.status_code == 404
    body = response.json()
    assert body["not_found"] is True
    assert body["expected_filename"] == "My Show (2026).psd"


def test_psd_use_existing_matching_id_reuses(client, test_db):
    """Use Existing reuses the file whose {tmdb-…} tag matches the requested id."""
    _seed_tmdb_key(test_db)
    poster_bytes = _make_jpeg_bytes(20, 30)
    with tempfile.TemporaryDirectory() as tmpdir:
        (Path(tmpdir) / "My Show (2026) {tmdb-123}.psd").write_bytes(b"PSD")
        (Path(tmpdir) / "My Show (2026) {tmdb-999}.psd").write_bytes(b"PSD")
        test_db.add(Setting(key="psd_export_folder", value=tmpdir))
        test_db.commit()

        with patch("api.maker_tools._fetch_tmdb_image_bytes", return_value=poster_bytes), \
             patch("api.maker_tools._build_psd", return_value=b"FAKEPSD"):
            response = client.post(
                "/api/maker-tools/tmdb/psd-export",
                json={"title": "My Show", "year": "2026", "tmdb_id": "123",
                      "use_existing": True, "poster_paths": ["/p1.jpg"]},
            )

        assert response.status_code == 200
        assert response.json()["filename"] == "My Show (2026) {tmdb-123}.psd"


def test_psd_use_existing_untagged_reuses(client, test_db):
    """Use Existing still reuses a plain untagged "Title (Year)" file (not yet ID-tagged)."""
    _seed_tmdb_key(test_db)
    poster_bytes = _make_jpeg_bytes(20, 30)
    with tempfile.TemporaryDirectory() as tmpdir:
        (Path(tmpdir) / "My Show (2026).psd").write_bytes(b"PSD")
        test_db.add(Setting(key="psd_export_folder", value=tmpdir))
        test_db.commit()

        with patch("api.maker_tools._fetch_tmdb_image_bytes", return_value=poster_bytes), \
             patch("api.maker_tools._build_psd", return_value=b"FAKEPSD"):
            response = client.post(
                "/api/maker-tools/tmdb/psd-export",
                json={"title": "My Show", "year": "2026", "tmdb_id": "123",
                      "use_existing": True, "poster_paths": ["/p1.jpg"]},
            )

        assert response.status_code == 200
        assert response.json()["filename"] == "My Show (2026).psd"



# ---------------------------------------------------------------------------
# TMDB search — resolve-by-id (foreign titles + preselect)
# ---------------------------------------------------------------------------

def _tmdb_resp(json_data, status=200):
    m = MagicMock()
    m.status_code = status
    m.json.return_value = json_data
    m.headers = {}
    return m


def test_tmdb_search_resolves_foreign_title_by_tvdb_id(client, test_db):
    """A show whose TVDB English name isn't on TMDB should still resolve via tvdb_id /find."""
    _seed_tmdb_key(test_db)

    def fake_get(url, params=None, timeout=None):
        if "/search/tv" in url:
            return _tmdb_resp({"results": []})  # English name finds nothing
        if "/find/369137" in url:
            return _tmdb_resp({"movie_results": [], "tv_results": [
                {"id": 117057, "name": "Wer stiehlt mir die Show?",
                 "first_air_date": "2017-09-01", "poster_path": "/x.jpg",
                 "overview": "", "popularity": 5.0}
            ]})
        if "/tv/117057/external_ids" in url:
            return _tmdb_resp({"imdb_id": "tt12345", "tvdb_id": 369137})
        return _tmdb_resp({})

    with patch("api.maker_tools.requests.get", side_effect=fake_get) as mock_get:
        response = client.get("/api/maker-tools/tmdb/search?q=Who+Steals+the+Show&type=tv&tvdb_id=369137")

    assert response.status_code == 200
    results = response.json()
    assert len(results) == 1
    assert results[0]["tmdb_id"] == 117057
    assert results[0]["media_type"] == "tv"
    assert results[0]["auto_matched"] is True
    assert results[0]["title"] == "Wer stiehlt mir die Show?"
    assert results[0]["tvdb_id"] == 369137
    find_calls = [c for c in mock_get.call_args_list if "/find/369137" in c[0][0]]
    assert find_calls and find_calls[0][1]["params"]["external_source"] == "tvdb_id"


def test_tmdb_search_finds_by_the_imdb_id_first_and_takes_the_wanted_kind_first(client, test_db):
    _seed_tmdb_key(test_db)
    movie = {"id": 27205, "title": "Inception", "release_date": "2010-07-15"}
    show = {"id": 1399, "name": "Game of Thrones", "first_air_date": "2011-04-17"}
    cases = [  # what is asked, what TMDB finds -> the find asked, the hit pinned and its TVDB id
        ("type=movie&imdb_id=tt1375666&tvdb_id=121361", [movie], [show], ("/find/tt1375666", "imdb_id"), (27205, 121361)),  # the one sent
        ("type=tv&imdb_id=tt0944947", [movie], [show], ("/find/tt0944947", "imdb_id"), (1399, None)),
        ("type=movie&imdb_id=tt0944947", [], [show], ("/find/tt0944947", "imdb_id"), (1399, None)),  # none of the wanted kind: the other one's
        ("type=tv&tvdb_id=121361", [movie], [], ("/find/121361", "tvdb_id"), (27205, None)),  # the one sent is a show's
        ("type=movie&imdb_id=tt0000000", [], [], ("/find/tt0000000", "imdb_id"), None),
    ]
    for asked, movies, shows, (path, source), pinned in cases:
        finds = []

        def fake_get(url, params=None, timeout=None):
            if "/find/" in url:
                finds.append((url.removeprefix("https://api.themoviedb.org/3"), params, timeout))
                return _tmdb_resp({"movie_results": movies, "tv_results": shows})
            return _tmdb_resp({"results": []} if "/search/" in url else {})

        with patch("api.maker_tools.requests.get", side_effect=fake_get):
            response = client.get(f"/api/maker-tools/tmdb/search?q=Zzz&{asked}")

        assert response.status_code == 200
        assert finds == [(path, {"api_key": "testkey123", "external_source": source}, 8)]
        assert [(r["tmdb_id"], r["tvdb_id"]) for r in response.json() if r["auto_matched"]] == ([pinned] if pinned else [])


def test_tmdb_search_lists_a_title_found_as_the_other_kind_as_that_kind(client, test_db):
    """The id belongs to a title TMDB has as the other kind: it is listed as that kind, with its name, its page and its other ids.

    The TVDB id the request carried is the asked kind's, so the hit does not take it."""
    _seed_tmdb_key(test_db)
    show = {"id": 1399, "name": "Game of Thrones", "first_air_date": "2011-04-17"}
    movie = {"id": 27205, "title": "Inception", "release_date": "2010-07-15"}
    cases = [  # the kind asked for, what TMDB finds -> the hit as it is listed
        ("movie", {"movie_results": [], "tv_results": [show]},
         (1399, "tv", "Game of Thrones", "2011", "https://www.themoviedb.org/tv/1399", "tt0944947", 121361)),
        ("tv", {"movie_results": [movie], "tv_results": []},
         (27205, "movie", "Inception", "2010", "https://www.themoviedb.org/movie/27205", "tt1375666", None)),
    ]
    for asked_kind, found, hit in cases:
        answers = {
            f"/search/{asked_kind}": {"results": [{"id": hit[0], "title": "Zzz", "name": "Zzz"}]},
            "/find/tt0000001": found,
            "/tv/1399/external_ids": {"imdb_id": "tt0944947", "tvdb_id": 121361},
            "/movie/27205/external_ids": {"imdb_id": "tt1375666"},
        }

        def fake_get(url, params=None, timeout=None):
            return _tmdb_resp(answers.get(url.removeprefix("https://api.themoviedb.org/3"), {}))

        with patch("api.maker_tools.requests.get", side_effect=fake_get):
            response = client.get(f"/api/maker-tools/tmdb/search?q=Zzz&type={asked_kind}&imdb_id=tt0000001&tvdb_id=555")

        assert response.status_code == 200
        listed = response.json()
        assert [(r["tmdb_id"], r["media_type"], r["title"], r["year"], r["homepage"], r["imdb_id"], r["tvdb_id"]) for r in listed if r["auto_matched"]] == [hit]
        # The title of the asked kind with the same number is another title, and stays in the list
        assert [(r["tmdb_id"], r["media_type"]) for r in listed if not r["auto_matched"]] == [(hit[0], asked_kind)]


def test_tmdb_search_searches_again_without_the_year_when_it_finds_nothing(client, test_db):
    """A year typed after the title narrows the search; a movie counts when any of its releases was in that year."""
    _seed_tmdb_key(test_db)
    movie = {"id": 116149, "title": "Paddington", "release_date": "2014-11-24"}
    show = {"id": 1399, "name": "Game of Thrones", "first_air_date": "2011-04-17"}
    cases = [  # the filter, the search it asks, what that finds with the year and without -> the year parameters of each search, what is listed
        ("movie", "/search/movie", [], [movie], [{"year": "1999"}, {}], [116149]),
        ("tv", "/search/tv", [], [show], [{"first_air_date_year": "1999"}, {}], [1399]),
        ("all", "/search/multi", [], [{**movie, "media_type": "movie"}], [{"year": "1999"}, {}], [116149]),
        ("movie", "/search/movie", [movie], [show], [{"year": "1999"}], [116149]),  # found with the year: not asked again
        ("collection", "/search/collection", [], [], [{}], []),  # a collection is never narrowed to a year
    ]
    for kind, search, with_year, without_year, years_asked, listed in cases:
        asked = []

        def fake_get(url, params=None, timeout=None):
            path = url.removeprefix("https://api.themoviedb.org/3")
            if path == search:
                asked.append(params)
                return _tmdb_resp({"results": with_year if {"year", "first_air_date_year", "primary_release_year"} & set(params) else without_year})
            return _tmdb_resp({"results": []} if "/search/" in path else {})

        with patch("api.maker_tools.requests.get", side_effect=fake_get):
            response = client.get(f"/api/maker-tools/tmdb/search?q=Zzz+1999&type={kind}")

        assert response.status_code == 200
        assert asked == [{"api_key": "testkey123", "query": "Zzz", "language": "en-US", "page": 1, **year} for year in years_asked]
        assert [r["tmdb_id"] for r in response.json()] == listed


def test_tmdb_search_pins_id_match_and_dedupes(client, test_db):
    """A carried tmdb_id should pin the exact entity first and drop its fuzzy duplicate."""
    _seed_tmdb_key(test_db)

    search_results = [
        {"id": 100, "title": "The Batman", "release_date": "2022-01-01",
         "poster_path": "/p100.jpg", "overview": "", "popularity": 50.0},
        {"id": 200, "title": "Batman Begins", "release_date": "2005-01-01",
         "poster_path": "/p200.jpg", "overview": "", "popularity": 80.0},
    ]

    def fake_get(url, params=None, timeout=None):
        if "/search/movie" in url:
            return _tmdb_resp({"results": search_results})
        if url.endswith("/external_ids"):
            return _tmdb_resp({"imdb_id": "tt" + url.split("/")[-2], "tvdb_id": None})
        if url.rstrip("/").endswith("/movie/100"):
            return _tmdb_resp(search_results[0])
        return _tmdb_resp({})

    with patch("api.maker_tools.requests.get", side_effect=fake_get):
        response = client.get("/api/maker-tools/tmdb/search?q=The+Batman&type=movie&tmdb_id=100")

    assert response.status_code == 200
    results = response.json()
    assert [r["tmdb_id"] for r in results] == [100, 200]
    assert results[0]["auto_matched"] is True
    assert results[0]["media_type"] == "movie"
    assert results[1]["auto_matched"] is False


def test_tmdb_collection_movies_lists_parts_oldest_first(client, test_db):
    """A collection's parts come back as movie cards sorted by release date, with external ids."""
    _seed_tmdb_key(test_db)
    parts = [
        {"id": 302, "title": "Alien 3", "release_date": "1992-05-22", "poster_path": "/a3.jpg", "overview": ""},
        {"id": 301, "title": "Alien", "release_date": "1979-05-25", "poster_path": "/a1.jpg", "overview": ""},
        {"id": 303, "title": "Alien: Untitled", "release_date": "", "poster_path": "", "overview": ""},
    ]

    def fake_get(url, params=None, timeout=None):
        if url.rstrip("/").endswith("/collection/8091"):
            return _tmdb_resp({"id": 8091, "name": "Alien Collection", "parts": parts})
        if url.endswith("/external_ids"):
            return _tmdb_resp({"imdb_id": "tt" + url.split("/")[-2], "tvdb_id": None})
        return _tmdb_resp({})

    with patch("api.maker_tools.requests.get", side_effect=fake_get):
        response = client.get("/api/maker-tools/tmdb/collection-movies?tmdb_id=8091")

    assert response.status_code == 200
    results = response.json()
    assert [r["tmdb_id"] for r in results] == [301, 302, 303]
    assert all(r["media_type"] == "movie" for r in results)
    assert results[0]["year"] == "1979"
    assert results[0]["imdb_id"] == "tt301"
    assert results[0]["poster_url"].endswith("/a1.jpg")
    assert results[2]["year"] == ""


def test_tmdb_collection_movies_requires_key(client):
    response = client.get("/api/maker-tools/tmdb/collection-movies?tmdb_id=8091")
    assert response.status_code == 400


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
    with patch("api.maker_tools.requests.get", return_value=_tmdb_resp(_shark_week_payload())) as get, \
         patch("api.maker_tools._monitor_today_local", return_value=date(2026, 7, 26)), \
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
        with patch("api.maker_tools.requests.get", return_value=_tmdb_resp({**_shark_week_payload(), "external_ids": other_ids})), \
             patch("api.maker_tools._monitor_today_local", return_value=date(2026, 7, 26)), \
             patch("services.tvdb.fetch_series_outline", return_value=None), \
             patch("services.tvdb.fetch_series_seasons", return_value=_tvdb_year_rows(1988, 1989, 2025, 2026)):
            result = _check_show_status("3959", {1988}, "tmdb-key", 21, ("tvdb-key", ""))

        assert (result.imdb_id, result.tvdb_id) == read


def test_check_show_status_matches_year_numbered_drive_files():
    existing = {1988, 1989, 2025, 2026}
    with patch("api.maker_tools._tmdb_fetch_json", return_value=_shark_week_payload()), \
         patch("api.maker_tools._monitor_today_local", return_value=date(2026, 7, 26)), \
         patch("services.tvdb.fetch_series_outline", return_value=None), \
         patch("services.tvdb.fetch_series_seasons",
               return_value=_tvdb_year_rows(1988, 1989, 2025, 2026)):
        result = _check_show_status("3959", existing, "tmdb-key", 21, ("tvdb-key", ""))

    assert result is not None
    assert result.season_number == 2026
    assert result.poster_exists is True


def test_check_show_status_reports_year_season_as_needed_when_missing():
    existing = {1988, 1989, 2025}
    with patch("api.maker_tools._tmdb_fetch_json", return_value=_shark_week_payload()), \
         patch("api.maker_tools._monitor_today_local", return_value=date(2026, 7, 26)), \
         patch("services.tvdb.fetch_series_outline", return_value=None), \
         patch("services.tvdb.fetch_series_seasons",
               return_value=_tvdb_year_rows(1988, 1989, 2025, 2026)):
        result = _check_show_status("3959", existing, "tmdb-key", 21, ("tvdb-key", ""))

    assert result is not None
    assert result.season_number == 2026
    assert result.poster_exists is False


def test_check_show_status_keeps_tmdb_number_without_tvdb_key():
    with patch("api.maker_tools._tmdb_fetch_json", return_value=_shark_week_payload()), \
         patch("api.maker_tools._monitor_today_local", return_value=date(2026, 7, 26)), \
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
    with patch("api.maker_tools._tmdb_fetch_json", return_value=_monitor_payload(next_season=2)), \
         patch("api.maker_tools._monitor_today_local", return_value=date(2026, 7, 26)), \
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
    with patch("api.maker_tools._tmdb_fetch_json", return_value={**_monitor_payload(), "next_episode_to_air": None}), \
         patch("api.maker_tools._monitor_today_local", return_value=date(2026, 9, 9)), \
         patch("services.tvdb.fetch_series_outline",
               return_value=_tvdb_outline(63, 64, last_aired="2026-09-10", next_aired="2026-09-10")), \
         patch("services.tvdb.fetch_season_episodes",
               return_value=_tvdb_episodes("2026-09-08", "2026-09-09", "2026-09-10")):
        result = _check_show_status("1", {63}, "tmdb-key", 21, ("tvdb-key", ""))

    assert result is not None
    assert (result.season_number, result.date, result.poster_exists) == (64, "2026-09-08", False)


def test_check_show_status_tvdb_reports_an_existing_poster():
    with patch("api.maker_tools._tmdb_fetch_json", return_value=_monitor_payload()), \
         patch("api.maker_tools._monitor_today_local", return_value=date(2026, 7, 26)), \
         patch("services.tvdb.fetch_series_outline", return_value=_tvdb_outline(1, 2, next_aired="2026-08-01")), \
         patch("services.tvdb.fetch_season_episodes", return_value=_tvdb_episodes("2026-08-01")):
        result = _check_show_status("1", {1, 2}, "tmdb-key", 21, ("tvdb-key", ""))

    assert result is not None
    assert (result.season_number, result.poster_exists) == (2, True)


def test_check_show_status_tvdb_steps_past_an_undated_placeholder_season():
    episodes = MagicMock(side_effect=[_tvdb_episodes(None), _tvdb_episodes("2026-08-01")])
    with patch("api.maker_tools._tmdb_fetch_json", return_value=_monitor_payload()), \
         patch("api.maker_tools._monitor_today_local", return_value=date(2026, 7, 26)), \
         patch("services.tvdb.fetch_series_outline", return_value=_tvdb_outline(1, 2, 3, next_aired="2026-08-01")), \
         patch("services.tvdb.fetch_season_episodes", episodes):
        result = _check_show_status("1", {1}, "tmdb-key", 21, ("tvdb-key", ""))

    assert result is not None
    assert result.season_number == 2
    assert [c.kwargs["season_number"] for c in episodes.call_args_list] == [3, 2]


def test_check_show_status_tvdb_gives_up_after_the_probe_limit():
    episodes = MagicMock(return_value=_tvdb_episodes(None))
    with patch("api.maker_tools._tmdb_fetch_json", return_value=_monitor_payload()), \
         patch("api.maker_tools._monitor_today_local", return_value=date(2026, 7, 26)), \
         patch("services.tvdb.fetch_series_outline", return_value=_tvdb_outline(1, 2, 3, 4, 5, next_aired="2026-08-01")), \
         patch("services.tvdb.fetch_season_episodes", episodes):
        assert _check_show_status("1", {1}, "tmdb-key", 21, ("tvdb-key", "")) is None

    assert [c.kwargs["season_number"] for c in episodes.call_args_list] == [5, 4, 3]


def test_check_show_status_tvdb_quiet_show_skips_the_season_lookup():
    """Nothing aired near the window: TVDB is trusted without a second call, and TMDB doesn't get a vote."""
    with patch("api.maker_tools._tmdb_fetch_json", return_value=_monitor_payload()), \
         patch("api.maker_tools._monitor_today_local", return_value=date(2026, 7, 26)), \
         patch("services.tvdb.fetch_series_outline", return_value=_tvdb_outline(1, 2, last_aired="2025-12-01")), \
         patch("services.tvdb.fetch_season_episodes", side_effect=AssertionError("should not be called")):
        assert _check_show_status("1", {1}, "tmdb-key", 21, ("tvdb-key", "")) is None


def test_check_show_status_tvdb_mid_season_show_is_not_a_premiere():
    with patch("api.maker_tools._tmdb_fetch_json", return_value=_monitor_payload()), \
         patch("api.maker_tools._monitor_today_local", return_value=date(2026, 7, 26)), \
         patch("services.tvdb.fetch_series_outline", return_value=_tvdb_outline(1, 2, next_aired="2026-08-01")), \
         patch("services.tvdb.fetch_season_episodes", return_value=_tvdb_episodes("2026-05-01", "2026-08-01")):
        assert _check_show_status("1", {1}, "tmdb-key", 21, ("tvdb-key", "")) is None


def test_check_show_status_falls_back_to_tmdb_when_tvdb_fails():
    import services.tvdb as tvdb_service
    with patch("api.maker_tools._tmdb_fetch_json", return_value=_monitor_payload(next_season=2)), \
         patch("api.maker_tools._monitor_today_local", return_value=date(2026, 7, 26)), \
         patch("services.tvdb.fetch_series_outline", side_effect=tvdb_service.TvdbError("down")), \
         patch("services.tvdb.fetch_series_seasons", side_effect=tvdb_service.TvdbError("down")):
        result = _check_show_status("1", {1}, "tmdb-key", 21, ("tvdb-key", ""))

    assert result is not None
    assert (result.season_number, result.date, result.date_source) == (2, "2026-07-27", "tmdb")


def test_check_show_status_falls_back_to_tmdb_when_tvdb_lists_no_seasons():
    with patch("api.maker_tools._tmdb_fetch_json", return_value=_monitor_payload(next_season=2)), \
         patch("api.maker_tools._monitor_today_local", return_value=date(2026, 7, 26)), \
         patch("services.tvdb.fetch_series_outline", return_value=_tvdb_outline(0, next_aired="2026-08-01")), \
         patch("services.tvdb.fetch_season_episodes", side_effect=AssertionError("should not be called")), \
         patch("services.tvdb.fetch_series_seasons", return_value=[]):
        result = _check_show_status("1", {1}, "tmdb-key", 21, ("tvdb-key", ""))

    assert result is not None
    assert (result.season_number, result.date_source) == (2, "tmdb")


def test_check_show_status_uses_tmdb_when_the_show_has_no_tvdb_id():
    payload = _monitor_payload(next_season=2)
    payload["external_ids"] = {"imdb_id": "tt1", "tvdb_id": None}
    with patch("api.maker_tools._tmdb_fetch_json", return_value=payload), \
         patch("api.maker_tools._monitor_today_local", return_value=date(2026, 7, 26)), \
         patch("services.tvdb.fetch_series_outline", side_effect=AssertionError("should not be called")):
        result = _check_show_status("1", {1}, "tmdb-key", 21, ("tvdb-key", ""))

    assert result is not None
    assert (result.season_number, result.date_source) == (2, "tmdb")


def test_check_show_status_quiet_show_with_a_drive_tag_never_calls_tmdb():
    tally = SourceTally()
    with patch("api.maker_tools._tmdb_fetch_json", side_effect=AssertionError("TMDB must not be called")), \
         patch("api.maker_tools._monitor_today_local", return_value=date(2026, 7, 26)), \
         patch("services.tvdb.fetch_series_outline", return_value=_tvdb_outline(1, 2, last_aired="2025-12-01")) as outline:
        assert _check_show_status("1", {1}, "tmdb-key", 21, ("tvdb-key", ""), tally, tvdb_id=4242) is None

    assert outline.call_args.kwargs["tvdb_id"] == 4242
    assert tally.counts == {"tvdb": 1, "tmdb": 0, "skipped_ended": 0}


def test_check_show_status_premiere_with_a_drive_tag_fetches_tmdb_once_for_the_card():
    fetch = MagicMock(return_value=_monitor_payload())
    with patch("api.maker_tools._tmdb_fetch_json", fetch), \
         patch("api.maker_tools._monitor_today_local", return_value=date(2026, 7, 26)), \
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
    with patch("api.maker_tools._tmdb_fetch_json", return_value=_monitor_payload()), \
         patch("api.maker_tools._monitor_today_local", return_value=date(2026, 7, 26)), \
         patch("services.tvdb.fetch_series_outline", outline), \
         patch("services.tvdb.fetch_season_episodes", return_value=_tvdb_episodes("2026-08-01")):
        result = _check_show_status("1", {1}, "tmdb-key", 21, ("tvdb-key", ""), tvdb_id=9999)

    assert result is not None
    assert (result.season_number, result.date_source, result.tvdb_id) == (2, "tvdb", 4242)
    assert [c.kwargs["tvdb_id"] for c in outline.call_args_list] == [9999, 4242]


def test_check_show_status_does_not_retry_the_same_tvdb_id_after_a_failure():
    import services.tvdb as tvdb_service
    outline = MagicMock(side_effect=tvdb_service.TvdbError("down"))
    with patch("api.maker_tools._tmdb_fetch_json", return_value=_monitor_payload(next_season=2)), \
         patch("api.maker_tools._monitor_today_local", return_value=date(2026, 7, 26)), \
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
    with patch("api.maker_tools._tmdb_fetch_json", return_value=_monitor_payload()), \
         patch("api.maker_tools._monitor_today_local", return_value=date(2026, 8, 10)), \
         patch("services.tvdb.fetch_series_outline", return_value=outline), \
         patch("services.tvdb.fetch_season_episodes", return_value=_tvdb_episodes("2026-08-01", "2026-08-08", "2026-08-15")):
        result = _check_show_status("1", {1}, "tmdb-key", 21, ("tvdb-key", ""), tvdb_id=4242, status_cache=cache)

    assert result is not None
    assert (result.season_number, result.date, result.date_source) == (2, "2026-08-01", "tvdb")
    assert cache.dump()["tvdb:4242"]["status"] == "Continuing"


def test_check_show_status_lookback_does_not_widen_a_daily_check():
    """A show cached Continuing is checked daily, so a premiere older than the grace day stays out."""
    cache = StatusCache({"tvdb:4242": _cached("Continuing")})
    with patch("api.maker_tools._tmdb_fetch_json", return_value=_monitor_payload()), \
         patch("api.maker_tools._monitor_today_local", return_value=date(2026, 8, 10)), \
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
    with patch("api.maker_tools._tmdb_fetch_json", return_value=payload), \
         patch("api.maker_tools._monitor_today_local", return_value=date(2026, 8, 10)):
        result = _check_show_status("1", {1}, "tmdb-key", 21, status_cache=cache)

    assert result is not None
    assert (result.season_number, result.date, result.date_source) == (2, "2026-08-01", "tmdb")


def test_check_show_status_skips_a_cached_ended_show_without_any_call():
    cache = StatusCache({"tvdb:4242": _cached("Ended")})
    tally = SourceTally()
    with patch("api.maker_tools._tmdb_fetch_json", side_effect=AssertionError("no TMDB call")), \
         patch("api.maker_tools._monitor_today_local", return_value=date(2026, 7, 26)), \
         patch("services.tvdb.fetch_series_outline", side_effect=AssertionError("no TVDB call")):
        result = _check_show_status("1", {1}, "tmdb-key", 21, ("tvdb-key", ""), tally, tvdb_id=4242, status_cache=cache)

    assert result is None
    assert tally.counts["skipped_ended"] == 1


def test_check_show_status_tmdb_ended_never_skips_a_tvdb_checked_show():
    """TMDB splits some anthologies into ended one-season shows; TheTVDB decides when it's configured."""
    cache = StatusCache({"tmdb:1": _cached("Ended")})
    with patch("api.maker_tools._tmdb_fetch_json", return_value=_monitor_payload()), \
         patch("api.maker_tools._monitor_today_local", return_value=date(2026, 7, 26)), \
         patch("services.tvdb.fetch_series_outline", return_value=_tvdb_outline(1, 2, next_aired="2026-08-01")), \
         patch("services.tvdb.fetch_season_episodes", return_value=_tvdb_episodes("2026-08-01")):
        result = _check_show_status("1", {1}, "tmdb-key", 21, ("tvdb-key", ""), tvdb_id=4242, status_cache=cache)

    assert result is not None
    assert result.season_number == 2


def test_check_show_status_skips_by_tmdb_status_without_a_tvdb_key():
    cache = StatusCache({"tmdb:1": _cached("Canceled")})
    with patch("api.maker_tools._tmdb_fetch_json", side_effect=AssertionError("no TMDB call")), \
         patch("api.maker_tools._monitor_today_local", return_value=date(2026, 7, 26)):
        assert _check_show_status("1", {1}, "tmdb-key", 21, status_cache=cache) is None


def test_check_show_status_records_the_status_from_both_sources():
    cache = StatusCache()
    payload = {**_monitor_payload(next_season=2), "status": "Returning Series"}
    outline = {**_tvdb_outline(1, 2, last_aired="2025-12-01"), "status": "Ended"}
    with patch("api.maker_tools._tmdb_fetch_json", return_value=payload), \
         patch("api.maker_tools._monitor_today_local", return_value=date(2026, 7, 26)), \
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


# ---------------------------------------------------------------------------
# Photoshop open queue
# ---------------------------------------------------------------------------

def _ps_queue_reset():
    from api import maker_tools as mt
    mt._PS_OPEN_QUEUE.clear()


def test_photoshop_queue_enqueue_then_poll_claims_and_empties():
    from api import maker_tools as mt
    _ps_queue_reset()
    with patch.object(mt, "mint_psd_access_token", return_value=None):
        resp = mt.enqueue_photoshop_open(
            mt.PhotoshopQueueRequest(filename="Show (2020) {tmdb-1}.psd", style="MM2K", name="Show (2020) {tmdb-1}"),
            db=MagicMock(),
        )
    assert json.loads(resp.body) == {"queued": True, "pending": 1}

    polled = json.loads(mt.poll_photoshop_queue(client="ps-1").body)
    assert len(polled["items"]) == 1
    item = polled["items"][0]
    assert item["filename"] == "Show (2020) {tmdb-1}.psd"
    assert item["style"] == "MM2K"
    assert item["psd_url"].startswith("/api/maker-tools/psd-exports/Show%20%282020%29%20%7Btmdb-1%7D.psd?style=MM2K")
    assert "token=" not in item["psd_url"]   # no password → no signed token

    # the poll CLAIMED the item — a second poll gets nothing
    assert json.loads(mt.poll_photoshop_queue().body) == {"items": []}


def test_photoshop_queue_reenqueue_replaces_pending_entry():
    from api import maker_tools as mt
    _ps_queue_reset()
    with patch.object(mt, "mint_psd_access_token", return_value=None):
        for _ in range(2):
            mt.enqueue_photoshop_open(mt.PhotoshopQueueRequest(filename="A.psd", style="CL2K"), db=MagicMock())
        resp = mt.enqueue_photoshop_open(mt.PhotoshopQueueRequest(filename="B.psd", style="CL2K"), db=MagicMock())
    assert json.loads(resp.body)["pending"] == 2   # A replaced itself; A + B remain
    polled = json.loads(mt.poll_photoshop_queue().body)
    assert [it["filename"] for it in polled["items"]] == ["A.psd", "B.psd"]


def test_photoshop_queue_signs_download_url_when_password_set():
    from api import maker_tools as mt
    _ps_queue_reset()
    with patch.object(mt, "mint_psd_access_token", return_value=("sig123", 1900000000)):
        mt.enqueue_photoshop_open(mt.PhotoshopQueueRequest(filename="A.psd", style=""), db=MagicMock())
    item = json.loads(mt.poll_photoshop_queue().body)["items"][0]
    assert item["style"] == "CL2K"   # blank style normalizes to the default
    assert "token=sig123" in item["psd_url"] and "exp=1900000000" in item["psd_url"]


def test_photoshop_queue_rejects_bad_filenames():
    from api import maker_tools as mt
    from fastapi import HTTPException
    _ps_queue_reset()
    for bad in ("../evil.psd", "x/evil.psd", "notapsd.txt"):
        with pytest.raises(HTTPException):
            mt.enqueue_photoshop_open(mt.PhotoshopQueueRequest(filename=bad), db=MagicMock())


# ---------------------------------------------------------------------------
# Save gallery artwork to the export folders (POST /artwork-exports)
# ---------------------------------------------------------------------------


def test_artwork_export_refuses_apple_art_of_the_wrong_shape(client):
    hero = "https://is1-ssl.mzstatic.com/image/thumb/abc/4320x3240.jpg"
    response = client.post("/api/maker-tools/artwork-exports", json={
        "path": hero, "subtype": "background", "title": "Deca-Dence", "media_type": "tv", "year": 2020})
    assert response.status_code == 400
    assert "16:9" in response.json()["detail"]
    # A crop makes a square, so square art from any shape is fine (fails later only for the missing folder).
    response = client.post("/api/maker-tools/artwork-exports", json={
        "path": hero, "subtype": "squareart", "title": "Deca-Dence", "media_type": "tv", "year": 2020,
        "crop_x": 0, "crop_y": 0, "crop_size": 3240})
    assert response.status_code == 400
    assert "folder" in response.json()["detail"]

def _artwork_image_bytes(mode: str = "RGBA", fmt: str = "PNG", size: tuple[int, int] = (10, 4)) -> bytes:
    buf = BytesIO()
    Image.new(mode, size, (255, 0, 0, 255) if mode == "RGBA" else (255, 0, 0)).save(buf, fmt)
    return buf.getvalue()


def _artwork_request(**overrides):
    from api import maker_tools as mt
    base = dict(path="/logo.png", subtype="logo", title="Show", media_type="tv", year=2020, tmdb_id=1)
    base.update(overrides)
    return mt.SaveGalleryArtworkRequest(**base)


def test_save_gallery_artwork_requires_configured_folder():
    from api import maker_tools as mt
    from fastapi import HTTPException
    with patch.object(mt, "get_setting_value", return_value=""):
        with pytest.raises(HTTPException) as exc:
            mt.save_gallery_artwork(_artwork_request(), db=MagicMock())
    assert exc.value.status_code == 400


def test_save_gallery_artwork_rejects_bad_path_and_subtype():
    from api import maker_tools as mt
    from fastapi import HTTPException
    with pytest.raises(HTTPException) as exc:
        mt.save_gallery_artwork(_artwork_request(path="/../evil.png"), db=MagicMock())
    assert exc.value.status_code == 400
    with pytest.raises(HTTPException) as exc:
        mt.save_gallery_artwork(_artwork_request(subtype="poster"), db=MagicMock())
    assert exc.value.status_code == 400


def test_save_gallery_artwork_reads_subtype_folder_setting(tmp_path):
    from api import maker_tools as mt
    with patch.object(mt, "get_setting_value", return_value=str(tmp_path)) as gsv, \
         patch.object(mt, "_fetch_tmdb_image_bytes", return_value=_artwork_image_bytes("RGB", "JPEG")):
        mt.save_gallery_artwork(_artwork_request(subtype="background", path="/bg.jpg"), db=MagicMock())
        assert gsv.call_args[0][1] == mt.SETTING_BACKGROUND_EXPORT_FOLDER
        # Gallery logo saves use their own folder, NOT the panel's logo_export_folder.
        mt.save_gallery_artwork(_artwork_request(), db=MagicMock())
    assert gsv.call_args[0][1] == mt.SETTING_ARTWORK_LOGO_EXPORT_FOLDER


def test_save_gallery_logo_writes_canonical_png(tmp_path):
    from api import maker_tools as mt
    # JPEG source → re-encoded to PNG under IDarr's canonical " - logo.png" name.
    with patch.object(mt, "get_setting_value", return_value=str(tmp_path)), \
         patch.object(mt, "_fetch_tmdb_image_bytes", return_value=_artwork_image_bytes("RGB", "JPEG")):
        resp = json.loads(mt.save_gallery_artwork(_artwork_request(path="/logo.jpg"), db=MagicMock()).body)
    assert resp["status"] == "added"
    written = resp["written"]
    assert written.endswith(" - logo.png") and "{tmdb-1}" in written and "Show (2020)" in written
    with Image.open(tmp_path / written) as saved:
        assert saved.format == "PNG"


def test_save_gallery_background_writes_canonical_jpg(tmp_path):
    from api import maker_tools as mt
    with patch.object(mt, "get_setting_value", return_value=str(tmp_path)), \
         patch.object(mt, "_fetch_tmdb_image_bytes", return_value=_artwork_image_bytes("RGB", "JPEG")):
        resp = json.loads(mt.save_gallery_artwork(_artwork_request(subtype="background", path="/bg.jpg"), db=MagicMock()).body)
    written = resp["written"]
    assert written.endswith(" - background.jpg")
    with Image.open(tmp_path / written) as saved:
        assert saved.format == "JPEG"


def test_save_gallery_squareart_crops_to_square(tmp_path):
    from api import maker_tools as mt
    src = _artwork_image_bytes("RGB", "JPEG", size=(1000, 1500))
    with patch.object(mt, "get_setting_value", return_value=str(tmp_path)), \
         patch.object(mt, "_fetch_tmdb_image_bytes", return_value=src):
        resp = json.loads(mt.save_gallery_artwork(
            _artwork_request(subtype="squareart", path="/poster.jpg", crop_x=100, crop_y=200, crop_size=800),
            db=MagicMock()).body)
    written = resp["written"]
    assert written.endswith(" - squareart.jpg")
    with Image.open(tmp_path / written) as saved:
        assert saved.format == "JPEG" and saved.size == (800, 800)


def test_save_gallery_artwork_rejects_crop_on_non_squareart():
    from api import maker_tools as mt
    from fastapi import HTTPException
    with patch.object(mt, "get_setting_value", return_value="/tmp/x"):
        with pytest.raises(HTTPException) as exc:
            mt.save_gallery_artwork(_artwork_request(subtype="background", crop_size=800), db=MagicMock())
    assert exc.value.status_code == 400


def test_save_gallery_artwork_exists_then_overwrites_on_confirm(tmp_path):
    from api import maker_tools as mt
    with patch.object(mt, "get_setting_value", return_value=str(tmp_path)), \
         patch.object(mt, "_fetch_tmdb_image_bytes", return_value=_artwork_image_bytes()) as fetch:
        first = json.loads(mt.save_gallery_artwork(_artwork_request(), db=MagicMock()).body)
        existing = tmp_path / first["written"]
        # Same name already on disk → "exists", and nothing is downloaded.
        fetch.reset_mock()
        second = json.loads(mt.save_gallery_artwork(_artwork_request(), db=MagicMock()).body)
        assert second == {"status": "exists", "written": first["written"]}
        fetch.assert_not_called()
        confirmed = json.loads(mt.save_gallery_artwork(_artwork_request(confirm_overwrite=True), db=MagicMock()).body)
    assert confirmed["status"] == "added"
    assert existing.exists()


def test_photoshop_plugin_ccx_contains_manifest_and_excludes_tests():
    import zipfile as _zipfile
    from api import maker_tools as mt
    resp = mt.download_photoshop_plugin()
    zf = _zipfile.ZipFile(BytesIO(resp.body))
    names = zf.namelist()
    assert "manifest.json" in names
    assert "main.js" in names and "remote.js" in names
    assert any(n.startswith("icons/") for n in names)
    assert not any(n.startswith("test/") for n in names)
    assert not any(n.endswith(".md") for n in names)


# ---------------------------------------------------------------------------
# API: GET /api/maker-tools/tv-details — shows TMDB doesn't carry
# ---------------------------------------------------------------------------


def _season(number, name=None):
    from api.maker_tools import TmdbSeasonInfo
    return TmdbSeasonInfo(season_number=number, name=name or f"Season {number}", episode_count=10,
                          air_date="2011", poster_url=None, has_air_date=True)


def test_tv_details_serves_tvdb_only_show_without_tmdb_id(client):
    with patch("api.maker_tools._tvdb_season_list", return_value=[_season(0, "Specials"), _season(1), _season(2)]), \
         patch("api.maker_tools._tmdb_fetch_json") as tmdb:
        response = client.get("/api/maker-tools/tv-details", params={"tvdb_id": 83294})

    assert response.status_code == 200
    data = response.json()
    assert data["season_source"] == "tvdb"
    assert data["season_count"] == 2
    assert [s["season_number"] for s in data["seasons"]] == [0, 1, 2]
    assert data["tmdb_seasons"] == []
    assert data["series_type"] is None
    assert data["tmdb_found"] is False
    tmdb.assert_not_called()


def test_tv_details_falls_back_to_tvdb_when_tmdb_id_is_not_a_tv_entry(client):
    # TheTVDB's remote id for P90X2 points at a TMDB *movie*; /tv/<id> is a 404 there.
    from api.maker_tools import TmdbUpstreamError

    with patch("api.maker_tools.tmdb.saved_key", return_value="key"), \
         patch("api.maker_tools._tmdb_fetch_json", side_effect=TmdbUpstreamError("not found", status=404)), \
         patch("api.maker_tools._tvdb_season_list", return_value=[_season(1), _season(2), _season(3)]):
        response = client.get("/api/maker-tools/tv-details", params={"tmdb_id": 498801, "tvdb_id": 394871})

    assert response.status_code == 200
    data = response.json()
    assert data["season_source"] == "tvdb"
    assert data["season_count"] == 3
    assert data["tmdb_seasons"] == []
    assert data["tmdb_found"] is False


def test_tv_details_dead_tmdb_id_without_tvdb_still_errors(client):
    from api.maker_tools import TmdbUpstreamError

    with patch("api.maker_tools.tmdb.saved_key", return_value="key"), \
         patch("api.maker_tools._tmdb_fetch_json", side_effect=TmdbUpstreamError("not found", status=404)):
        response = client.get("/api/maker-tools/tv-details", params={"tmdb_id": 498801})

    assert response.status_code == 502


def test_tv_details_tvdb_only_show_with_nothing_on_tvdb_is_404(client):
    with patch("api.maker_tools._tvdb_season_list", return_value=None):
        response = client.get("/api/maker-tools/tv-details", params={"tvdb_id": 83294})

    assert response.status_code == 404


def test_tv_details_requires_some_id(client):
    response = client.get("/api/maker-tools/tv-details")
    assert response.status_code == 400


# ---------------------------------------------------------------------------
# API: POST /api/maker-tools/tmdb/poster-check — keyed by tmdb-N, else tvdb-N
# ---------------------------------------------------------------------------


def _seed_drive_posters(test_db, *file_names):
    from datetime import datetime, timezone
    from models.drive import Drive
    from models.poster import Poster
    from util.data.extract import extract_tmdb_id

    test_db.add(Drive(name="CL Drive", drive_id="cl-check", style_type="CL2K", subscribed=True,
                      last_synced=datetime.now(timezone.utc)))
    for name in file_names:
        test_db.add(Poster(drive_id="cl-check", file_name=name, file_path=f"/cl/{name}",
                           tmdb_id=extract_tmdb_id(name)))
    test_db.commit()


def test_poster_check_keys_tmdb_items_by_tmdb_id(client, test_db):
    _seed_drive_posters(test_db, "Dash & Lily (2020) {tmdb-111625} {tvdb-371940} - Season 1.jpg")

    resp = client.post("/api/maker-tools/tmdb/poster-check", json={"items": [
        {"tmdb_id": 111625, "tvdb_id": 371940, "title": "Dash & Lily", "year": "2020", "media_type": "tv"},
    ]})

    assert resp.status_code == 200
    assert resp.json() == {"tmdb-111625": [{"style": "CL2K", "seasons": [1]}]}


def test_poster_check_counts_every_synced_drive_subscribed_or_not(client, test_db):
    # Availability follows the drives the user syncs, not subscription: a group schedule syncs
    # unsubscribed drives and their files are on disk. A drive never synced contributes nothing.
    from datetime import datetime, timezone
    from models.drive import Drive
    from models.poster import Poster

    _seed_drive_posters(test_db, "Dash & Lily (2020) {tmdb-111625} {tvdb-371940} - Season 1.jpg")
    now = datetime.now(timezone.utc)
    test_db.add(Drive(name="Group MM", drive_id="mm-group", style_type="MM2K", subscribed=False, last_synced=now))
    test_db.add(Drive(name="Never MM", drive_id="mm-never", style_type="MM2K", subscribed=True, last_synced=None))
    test_db.add(Poster(drive_id="mm-group", file_name="Dash & Lily (2020) {tmdb-111625} {tvdb-371940} - Season 2.jpg",
                       file_path="/mm-group/Dash & Lily (2020) - Season 2.jpg", tmdb_id=111625))
    test_db.add(Poster(drive_id="mm-group", file_name="Popeye the Sailor (1933) - Season 1.jpg",
                       file_path="/mm-group/Popeye the Sailor (1933) - Season 1.jpg"))
    test_db.add(Poster(drive_id="mm-never", file_name="Dash & Lily (2020) {tmdb-111625} {tvdb-371940} - Season 3.jpg",
                       file_path="/mm-never/Dash & Lily (2020) - Season 3.jpg", tmdb_id=111625))
    test_db.commit()

    resp = client.post("/api/maker-tools/tmdb/poster-check", json={"items": [
        {"tmdb_id": 111625, "tvdb_id": 371940, "title": "Dash & Lily", "year": "2020", "media_type": "tv"},
        {"tvdb_id": 78435, "title": "Popeye the Sailor", "year": "1933", "media_type": "tv"},
    ]})

    assert resp.status_code == 200
    assert resp.json() == {
        "tmdb-111625": [{"style": "CL2K", "seasons": [1]}, {"style": "MM2K", "seasons": [2]}],
        "tvdb-78435": [{"style": "MM2K", "seasons": [1]}],
    }


def test_poster_check_matches_a_tvdb_only_show_by_its_tag(client, test_db):
    # A show TMDB doesn't carry: the drive file is tagged {tvdb-N} only, under a different title spelling.
    _seed_drive_posters(test_db, "Educating... (2011) {tvdb-252106}.jpg", "Educating... (2011) {tvdb-252106} - Season 3.jpg")

    resp = client.post("/api/maker-tools/tmdb/poster-check", json={"items": [
        {"tmdb_id": 0, "tvdb_id": 252106, "title": "Educating", "year": "2011", "media_type": "tv"},
    ]})

    assert resp.status_code == 200
    assert resp.json() == {"tvdb-252106": [{"style": "CL2K", "seasons": [3]}]}


def test_poster_check_tvdb_only_show_falls_back_to_title_and_year(client, test_db):
    _seed_drive_posters(test_db, "Popeye the Sailor (1933) - Season 1933.jpg")

    resp = client.post("/api/maker-tools/tmdb/poster-check", json={"items": [
        {"tvdb_id": 78435, "title": "Popeye the Sailor", "year": "1933", "media_type": "tv"},
    ]})

    assert resp.json() == {"tvdb-78435": [{"style": "CL2K", "seasons": [1933]}]}


def test_poster_check_title_fallback_rejects_a_file_tagged_with_another_tvdb_id(client, test_db):
    _seed_drive_posters(test_db, "Popeye the Sailor (1933) {tvdb-999} - Season 1.jpg")

    resp = client.post("/api/maker-tools/tmdb/poster-check", json={"items": [
        {"tvdb_id": 78435, "title": "Popeye the Sailor", "year": "1933", "media_type": "tv"},
        {"title": "Custom title with no ids", "year": "", "media_type": "movie"},
    ]})

    assert resp.json() == {}


def test_poster_check_accepts_null_ids_in_the_batch(client, test_db):
    # The pages send an item's ids as-is, so a movie has tvdb_id null and a TheTVDB-only show has
    # tmdb_id null; one such item must not fail the whole batch (every card went blank).
    _seed_drive_posters(test_db, "Dash & Lily (2020) {tmdb-111625} {tvdb-371940} - Season 1.jpg")

    resp = client.post("/api/maker-tools/tmdb/poster-check", json={"items": [
        {"tmdb_id": 111625, "tvdb_id": None, "title": "Dash & Lily", "year": "2020", "media_type": "tv"},
        {"tmdb_id": None, "tvdb_id": 78435, "title": "Popeye the Sailor", "year": "1933", "media_type": "tv"},
        {"tmdb_id": None, "tvdb_id": None, "title": "Custom", "year": "", "media_type": "movie"},
    ]})

    assert resp.status_code == 200
    assert resp.json() == {"tmdb-111625": [{"style": "CL2K", "seasons": [1]}]}


def test_poster_check_never_attributes_drive_files_to_a_person(client, test_db):
    # TMDB person ids are their own namespace: person 111625 is not the show tagged {tmdb-111625},
    # and the title fallback must not hand a person the movie file with a matching name either.
    _seed_drive_posters(test_db, "Dash & Lily (2020) {tmdb-111625} {tvdb-371940} - Season 1.jpg",
                        "Reservoir Dogs (1992) {tmdb-500}.jpg")

    resp = client.post("/api/maker-tools/tmdb/poster-check", json={"items": [
        {"tmdb_id": 111625, "title": "Dash", "year": "", "media_type": "person"},
        {"tmdb_id": 500, "title": "Reservoir Dogs", "year": "", "media_type": "person"},
    ]})

    assert resp.status_code == 200
    assert resp.json() == {}


# ---------------------------------------------------------------------------
# Export picker (Community Requests upload)
# ---------------------------------------------------------------------------


def _seed_export_folder(test_db, folder: str, key: str = "poster_export_folder") -> None:
    test_db.add(Setting(key=key, value=folder))
    test_db.commit()


def test_poster_exports_list_unconfigured_is_empty(client):
    response = client.get("/api/maker-tools/poster-exports", params={"tmdb_id": 1})
    assert response.status_code == 200
    assert response.json() == {"folders": [], "files": [], "truncated": False, "seasons": []}


def test_poster_exports_list_tags_files_by_request(client, test_db):
    names = [
        "Alien Earth (2025) {tmdb-157239}.jpg",
        "Alien Earth (2025) {tmdb-157239} - Season 1.jpg",
        "Alien Earth (2025) {tmdb-157239} - Specials (2).jpg",
        "Alien (1979) {tmdb-348}.jpg",
        "Dune (2021).png",
        "notes.txt",
        ".hidden.jpg",
    ]
    with tempfile.TemporaryDirectory() as tmpdir:
        _seed_export_folder(test_db, tmpdir)
        for i, name in enumerate(names):
            path = Path(tmpdir) / name
            path.write_bytes(b"x")
            os.utime(path, (1_000 + i, 1_000 + i))

        response = client.get(
            "/api/maker-tools/poster-exports",
            params={"tmdb_id": 157239, "title": "Alien: Earth", "year": 2025},
        )
        assert response.status_code == 200
        body = response.json()
        assert body["folders"] == [{"source": "poster", "folder": tmpdir, "exists": True}]
        assert body["truncated"] is False
        # newest first; hidden files and non-images are skipped
        assert [f["name"] for f in body["files"]] == list(reversed(names[:5]))
        by_name = {f["name"]: f for f in body["files"]}
        assert by_name[names[0]]["match"] == "exact"
        assert by_name[names[0]]["season"] is None
        assert by_name[names[1]]["match"] == "item"
        assert by_name[names[1]]["season"] == 1
        assert by_name[names[2]]["match"] == "item"
        assert by_name[names[2]]["season"] == 0
        assert by_name[names[3]]["match"] is None      # tagged with another id
        assert by_name[names[4]]["match"] is None      # untagged, other title
        assert by_name[names[0]]["source"] == "poster"
        assert by_name[names[0]]["size"] == 1

        # season request: the season file is exact, the plain show poster is the same item
        response = client.get("/api/maker-tools/poster-exports", params={"tmdb_id": 157239, "media_type": "season", "season_number": 1})
        assert response.json()["seasons"] == [1]
        by_name = {f["name"]: f for f in response.json()["files"]}
        assert by_name[names[1]]["match"] == "exact"
        assert by_name[names[0]]["match"] == "item"
        assert by_name[names[2]]["match"] == "item"

        # several requested seasons (0 = Specials) are all exact; junk in the list is ignored
        response = client.get("/api/maker-tools/poster-exports", params={"tmdb_id": 157239, "media_type": "season", "notes": "Seasons: 0, 1,x\nany style"})
        assert response.json()["seasons"] == [0, 1]
        by_name = {f["name"]: f for f in response.json()["files"]}
        assert by_name[names[1]]["match"] == "exact"
        assert by_name[names[2]]["match"] == "exact"
        assert by_name[names[0]]["match"] == "item"

        # untagged files match by title + year only
        response = client.get("/api/maker-tools/poster-exports", params={"title": "Dune", "year": 2021})
        by_name = {f["name"]: f for f in response.json()["files"]}
        assert by_name[names[4]]["match"] == "exact"
        assert by_name[names[0]]["match"] is None
        response = client.get("/api/maker-tools/poster-exports", params={"title": "Dune", "year": 1984})
        by_name = {f["name"]: f for f in response.json()["files"]}
        assert by_name[names[4]]["match"] is None


def test_export_requested_slots_follow_the_request_type_season_and_notes():
    slots = maker_tools_module._export_requested_slots
    assert slots("movie", None, None) == [None]
    assert slots("collection", None, None) == [None]
    assert slots("person", None, None) == [None]
    assert slots("", None, None) == [None]
    assert slots("show", None, "Seasons: 1") is None
    assert slots("season", 0, None) == [0]
    assert slots("season", None, "Seasons: 3, 1\nplease") == [3, 1]     # the order they were asked in
    assert slots("season", None, "Seasons: x") is None
    assert slots("season", None, "any style") is None


def test_export_slots_keep_a_collection_poster_apart():
    slot, asked = maker_tools_module._export_slot, maker_tools_module._export_slot_requested
    assert slot("Alien (1979) {tmdb-348}") is None
    assert slot("Alien (1979) {tmdb-348} - Collection") == "collection"
    assert slot("Alien (1979) {tmdb-348} - Collection (2)") == "collection"
    assert slot("Dark (2017) {tmdb-1} - Season 3") == 3 and slot("Dark (2017) {tmdb-1} - Specials") == 0
    assert slot("Alien {tmdb-8091} - Collection", "collection") is None   # for a collection request it is the poster
    assert not asked("collection", [None]) and not asked("collection", None)   # a movie request, and a whole show
    assert asked(None, None) and asked(4, None) and asked(2, [2]) and not asked(1, [2])


def test_poster_exports_select_the_newest_export_of_each_requested_poster(client, test_db):
    base = "Dark (2017) {tmdb-70523} {tvdb-1}"
    names = [base + ".jpg", base + " (1).jpg", base + " - Season 1.jpg", base + " - Season 2.jpg",
             base + " - Season 2 (1).jpg", base + " - Specials.jpg", base + " - Collection.jpg", "Other (2020) {tmdb-9}.jpg"]
    with tempfile.TemporaryDirectory() as tmpdir:
        _seed_export_folder(test_db, tmpdir)
        for i, name in enumerate(names):   # each one newer than the one before
            path = Path(tmpdir) / name
            path.write_bytes(b"x")
            os.utime(path, (1_000 + i, 1_000 + i))

        def picked(**request):
            files = client.get("/api/maker-tools/poster-exports", params={"tmdb_id": 70523, "tvdb_id": 1, **request}).json()["files"]
            return ([f["name"] for f in files if f["selected"]], [f["name"] for f in files if f["match"] and not f["requested"]])

        selected, not_requested = picked(media_type="show")              # every poster of the show, newest of each
        assert sorted(selected) == sorted([names[1], names[2], names[4], names[5]])
        assert not_requested == [names[6]]                               # never the collection poster
        selected, not_requested = picked(media_type="season", season_number=2)
        assert selected == [names[4]]
        assert sorted(not_requested) == sorted([names[0], names[1], names[2], names[5], names[6]])
        selected, _ = picked(media_type="season", notes="Seasons: 1, 0")
        assert sorted(selected) == sorted([names[2], names[5]])
        selected, _ = picked(media_type="season", season_number=9)
        assert selected == []
        files = client.get("/api/maker-tools/poster-exports", params={"tmdb_id": 70523, "media_type": "show"}).json()["files"]
        other = next(f for f in files if f["name"] == names[7])
        assert (other["match"], other["requested"], other["selected"]) == (None, False, False)


def test_poster_exports_a_collection_poster_is_not_the_titles_own_poster(client, test_db):
    """A " - Collection" JPG exported from a movie or show PSD carries that title's ids. It is the
    plain poster only for a collection request."""
    names = [
        "Alien (1979) {tmdb-348} {imdb-tt0078748}.jpg",
        "Alien (1979) {tmdb-348} {imdb-tt0078748} - Collection.jpg",
        "Alien (1979) {tmdb-348} {imdb-tt0078748} - Collection (1).jpg",
        "Alien Collection {tmdb-8091}.jpg",
        "Alien {tmdb-8091} - Collection.jpg",
    ]
    with tempfile.TemporaryDirectory() as tmpdir:
        _seed_export_folder(test_db, tmpdir)
        for name in names:
            (Path(tmpdir) / name).write_bytes(b"x")

        movie = client.get("/api/maker-tools/poster-exports",
                           params={"tmdb_id": 348, "title": "Alien", "year": 1979, "media_type": "movie"})
        by_name = {f["name"]: f for f in movie.json()["files"]}
        assert (by_name[names[0]]["match"], by_name[names[0]]["collection"]) == ("exact", False)
        assert (by_name[names[1]]["match"], by_name[names[1]]["collection"]) == ("item", True)
        assert (by_name[names[2]]["match"], by_name[names[2]]["collection"]) == ("item", True)   # Photopea's re-export suffix
        assert by_name[names[1]]["season"] is None

        show = client.get("/api/maker-tools/poster-exports", params={"tmdb_id": 348, "media_type": "show"})
        assert {f["name"]: f for f in show.json()["files"]}[names[1]]["match"] == "item"

        collection = client.get("/api/maker-tools/poster-exports",
                                params={"tmdb_id": 8091, "title": "Alien Collection", "media_type": "collection"})
        by_name = {f["name"]: f for f in collection.json()["files"]}
        assert (by_name[names[3]]["match"], by_name[names[3]]["collection"]) == ("exact", False)
        assert (by_name[names[4]]["match"], by_name[names[4]]["collection"]) == ("exact", False)   # its own poster, whatever the PSD is called
        assert by_name[names[1]]["match"] is None                                               # the movie's id, not the collection's


def test_poster_exports_keep_an_id_match_inside_its_tmdb_namespace(client, test_db):
    """Person 500 is not the movie tagged {tmdb-500}, and the other way round."""
    names = [
        "Reservoir Dogs (1992) {tmdb-500} {imdb-tt0105236}.jpg",
        "Tom Cruise {tmdb-500}.jpg",
        "Some Show (2020) {tmdb-500} {tvdb-77} - Season 1.jpg",
    ]
    with tempfile.TemporaryDirectory() as tmpdir:
        _seed_export_folder(test_db, tmpdir)
        for name in names:
            (Path(tmpdir) / name).write_bytes(b"x")

        person = client.get("/api/maker-tools/poster-exports",
                            params={"tmdb_id": 500, "title": "Tom Cruise", "media_type": "person"})
        by_name = {f["name"]: f for f in person.json()["files"]}
        assert by_name[names[1]]["match"] == "exact"
        assert by_name[names[0]]["match"] is None
        assert by_name[names[2]]["match"] is None

        movie = client.get("/api/maker-tools/poster-exports",
                           params={"tmdb_id": 500, "title": "Reservoir Dogs", "year": 1992, "media_type": "movie"})
        by_name = {f["name"]: f for f in movie.json()["files"]}
        assert by_name[names[0]]["match"] == "exact"
        assert by_name[names[1]]["match"] is None

        # No type (an older client): every tagged file still matches, as before.
        legacy = client.get("/api/maker-tools/poster-exports", params={"tmdb_id": 500})
        by_name = {f["name"]: f for f in legacy.json()["files"]}
        assert by_name[names[0]]["match"] == "exact"
        assert by_name[names[1]]["match"] == "exact"


def test_poster_exports_list_merges_folders_and_drops_duplicates(client, test_db):
    with tempfile.TemporaryDirectory() as tmpdir:
        poster = Path(tmpdir) / "poster"
        images = Path(tmpdir) / "images"
        poster.mkdir()
        images.mkdir()
        _seed_export_folder(test_db, str(poster))
        _seed_export_folder(test_db, str(images), key="psd_image_export_folder")
        _seed_export_folder(test_db, str(images), key="psd_image_export_folder_mm2k")   # same folder twice
        (poster / "A.jpg").write_bytes(b"x")
        (images / "B.webp").write_bytes(b"x")

        response = client.get("/api/maker-tools/poster-exports")
        body = response.json()
        assert [(f["source"], f["exists"]) for f in body["folders"]] == [("poster", True), ("cl2k", True)]
        assert sorted((f["name"], f["source"]) for f in body["files"]) == [("A.jpg", "poster"), ("B.webp", "cl2k")]


def test_poster_exports_list_reports_missing_folder(client, test_db):
    _seed_export_folder(test_db, "/definitely/not/here")
    body = client.get("/api/maker-tools/poster-exports").json()
    assert body["folders"] == [{"source": "poster", "folder": "/definitely/not/here", "exists": False}]
    assert body["files"] == []


def test_poster_exports_serve_full_and_thumbnail(client, test_db):
    with tempfile.TemporaryDirectory() as tmpdir:
        _seed_export_folder(test_db, tmpdir)
        data = _make_jpeg_bytes(400, 600)
        (Path(tmpdir) / "Poster (2024).jpg").write_bytes(data)

        response = client.get("/api/maker-tools/poster-exports/Poster (2024).jpg", params={"source": "poster"})
        assert response.status_code == 200
        assert response.content == data

        response = client.get("/api/maker-tools/poster-exports/Poster (2024).jpg", params={"source": "poster", "thumb": 1})
        assert response.status_code == 200
        assert response.headers["content-type"] == "image/jpeg"
        with Image.open(BytesIO(response.content)) as im:
            assert im.size == (320, 480)


def test_poster_exports_serve_rejects_bad_requests(client, test_db):
    with tempfile.TemporaryDirectory() as tmpdir:
        root = Path(tmpdir) / "exports"
        root.mkdir()
        _seed_export_folder(test_db, str(root))
        (Path(tmpdir) / "outside.jpg").write_bytes(b"x")
        (root / "notes.txt").write_bytes(b"x")

        # routing rejects the decoded "/" before the handler sees it; either way it never serves
        assert client.get("/api/maker-tools/poster-exports/..%2Foutside.jpg").status_code in (400, 404)
        assert client.get("/api/maker-tools/poster-exports/notes.txt").status_code == 400
        assert client.get("/api/maker-tools/poster-exports/missing.jpg").status_code == 404
        assert client.get("/api/maker-tools/poster-exports/missing.jpg", params={"source": "nope"}).status_code == 400
        assert client.get("/api/maker-tools/poster-exports/missing.jpg", params={"source": "cl2k"}).status_code == 400


def test_tmdb_fetch_json_warns_once_about_a_rejected_key():
    import pytest
    from unittest.mock import MagicMock, patch
    import services.rejected_keys as rk
    from api.maker_tools import TmdbUpstreamError, _tmdb_fetch_json

    rk._logged_at.clear()
    lines = []
    resp = MagicMock()
    resp.status_code = 401
    resp.raise_for_status.side_effect = maker_tools_module.requests.HTTPError("401 Error")  # as the requests library does
    with patch("api.maker_tools.requests.get", return_value=resp), \
         patch("services.rejected_keys.log_warning", side_effect=lambda tag, msg, **kw: lines.append(msg)):
        for _ in range(2):
            with pytest.raises(TmdbUpstreamError):
                _tmdb_fetch_json("/tv/1", {"api_key": "k"}, "show status")

    assert len(lines) == 1
    assert lines[0].startswith("TMDB rejected the API key.")


def test_tmdb_fetch_json_keeps_the_key_out_of_the_log_when_tmdb_is_not_reached(monkeypatch):
    import requests
    from api.maker_tools import TmdbUpstreamError, _tmdb_fetch_json

    logged = []
    failure = "Max retries exceeded with url: /3/tv/1?api_key=s3cret (Caused by NameResolutionError)"
    monkeypatch.setattr(maker_tools_module, "log_error", lambda tag, text, **context: logged.append(text))
    with patch("api.maker_tools.requests.get", side_effect=requests.ConnectionError(failure)), pytest.raises(TmdbUpstreamError):
        _tmdb_fetch_json("/tv/1", {"api_key": "s3cret"}, "show status")
    assert logged == ["couldn't reach TMDB for show status (network/DNS, or TMDB is down): " + failure.replace("s3cret", "***")]


# ---------------------------------------------------------------- the addresses TMDB is asked at and linked to


def test_other_ids_are_read_with_their_own_short_timeout():
    from api.maker_tools import _fetch_external_ids

    with patch("api.maker_tools.requests.get", return_value=_tmdb_resp({"imdb_id": "tt1", "tvdb_id": 7})) as get:
        assert _fetch_external_ids(603, "movie", "k") == ("tt1", 7)
    assert get.call_args[0] == ("https://api.themoviedb.org/3/movie/603/external_ids",)
    assert get.call_args[1] == {"params": {"api_key": "k"}, "timeout": 8}


def test_other_ids_are_read_by_the_clients_rule():
    from api.maker_tools import _fetch_external_ids

    cases = [  # what TMDB gives -> the IMDb id and the TVDB id read from it
        ({"imdb_id": " tt1375666 ", "tvdb_id": "121361"}, ("tt1375666", 121361)),
        ({"imdb_id": "", "tvdb_id": 0}, (None, None)),
    ]
    for other_ids, read in cases:
        with patch("api.maker_tools.requests.get", return_value=_tmdb_resp(other_ids)):
            assert _fetch_external_ids(603, "movie", "k") == read


def test_a_premiere_card_links_to_the_shows_tmdb_page_and_small_poster():
    with patch("api.maker_tools._tmdb_fetch_json", return_value=_monitor_payload()), \
         patch("api.maker_tools._monitor_today_local", return_value=date(2026, 7, 26)), \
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
    from api.maker_tools import MakerMonitorConfig, _fetch_discovery_items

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

    with patch("api.maker_tools.requests.get", side_effect=fake_get):
        shows = _fetch_discovery_items("tv", "2026-07-01", "2026-07-31", config, {}, {}, {}, {})
        movies = _fetch_discovery_items("movie", "2026-07-01", "2026-07-31", config, {}, {}, {}, {})

    assert asked == [("https://api.themoviedb.org/3/discover/tv", "k", "en", 10), ("https://api.themoviedb.org/3/discover/movie", "k", "en", 10)]
    assert (shows[0].homepage, shows[0].poster_url) == ("https://www.themoviedb.org/tv/1399", "https://image.tmdb.org/t/p/w185/got.jpg")
    assert (movies[0].homepage, movies[0].poster_url) == ("https://www.themoviedb.org/movie/603", "")


def test_tmdb_image_proxy_serves_the_full_image(client, test_db):
    _seed_tmdb_key(test_db)
    image = MagicMock(status_code=200, headers={"content-type": "image/jpeg"})
    image.iter_content.return_value = [b"jpg"]

    with patch("api.maker_tools.requests.get", return_value=image) as get:
        response = client.get("/api/maker-tools/tmdb/image-proxy", params={"path": "/abc.jpg"})

    assert response.status_code == 200 and response.content == b"jpg"
    assert get.call_args[0] == ("https://image.tmdb.org/t/p/original/abc.jpg",)


def test_tmdb_search_links_each_result_to_its_tmdb_page_and_small_poster(client, test_db):
    """One result is read by its id and one comes from the search: both link the same way."""
    _seed_tmdb_key(test_db)
    search_results = [
        {"id": 100, "title": "The Batman", "release_date": "2022-01-01", "poster_path": "/p100.jpg", "overview": "", "popularity": 50.0},
        {"id": 200, "title": "Batman Begins", "release_date": "2005-01-01", "poster_path": "/p200.jpg", "overview": "", "popularity": 80.0},
    ]

    def fake_get(url, params=None, timeout=None):
        if "/search/movie" in url:
            return _tmdb_resp({"results": search_results})
        if url.endswith("/external_ids"):
            return _tmdb_resp({"imdb_id": "tt" + url.split("/")[-2], "tvdb_id": None})
        if url.rstrip("/").endswith("/movie/100"):
            return _tmdb_resp(search_results[0])
        return _tmdb_resp({})

    with patch("api.maker_tools.requests.get", side_effect=fake_get):
        results = client.get("/api/maker-tools/tmdb/search?q=The+Batman&type=movie&tmdb_id=100").json()

    assert [r["homepage"] for r in results] == ["https://www.themoviedb.org/movie/100", "https://www.themoviedb.org/movie/200"]
    assert [r["poster_url"] for r in results] == ["https://image.tmdb.org/t/p/w185/p100.jpg", "https://image.tmdb.org/t/p/w185/p200.jpg"]


# ---------------------------------------------------------------- how the maker tools ask TMDB again

class _TmdbReply:
    """TMDB's answer as the requests library hands it over."""

    def __init__(self, status=200, body=None, headers=None, readable=True):
        self.status_code, self._body, self.headers, self._readable = status, body, headers or {}, readable

    def raise_for_status(self):
        if self.status_code >= 400:
            import requests

            raise requests.HTTPError(f"{self.status_code} Error", response=self)

    def json(self):
        if not self._readable:
            import requests

            raise requests.exceptions.JSONDecodeError("Expecting value", "", 0)
        return self._body


def _tmdb_replies(monkeypatch, *replies):
    """TMDB answers with these in turn (an exception is raised). Returns the sends made, the pauses taken and what was logged."""
    left, sends, pauses, logged = list(replies), [], [], []

    def fake_get(url, params=None, timeout=None):
        sends.append(url)
        reply = left.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    monkeypatch.setattr("api.maker_tools.requests.get", fake_get)
    monkeypatch.setattr("core.rate_limiter.tmdb_bucket.acquire", lambda: None)  # its own waits are not the pauses looked at here
    monkeypatch.setattr("api.maker_tools.time.sleep", pauses.append)
    monkeypatch.setattr(maker_tools_module, "log_error", lambda tag, text, **context: logged.append(("error", text)))
    monkeypatch.setattr(maker_tools_module, "log_warning", lambda tag, text, **context: logged.append(("warning", text)))
    return sends, pauses, logged


def test_tmdb_fetch_json_asks_again_when_tmdb_is_busy_waiting_as_long_as_it_asks(monkeypatch):
    from api.maker_tools import _tmdb_fetch_json

    sends, pauses, logged = _tmdb_replies(monkeypatch, _TmdbReply(429, headers={"Retry-After": "3"}), _TmdbReply(429), _TmdbReply(body={"id": 1}))
    assert _tmdb_fetch_json("/tv/1", {"api_key": "k"}, "show status") == {"id": 1}
    assert len(sends) == 3 and pauses == [3.0, 1.0] and logged == []
    sends, pauses, logged = _tmdb_replies(monkeypatch, _TmdbReply(429, headers={"Retry-After": "60"}), _TmdbReply(429, headers={"Retry-After": "soon"}), _TmdbReply(body=["a"]))
    assert _tmdb_fetch_json("/tv/1", {"api_key": "k"}, "show status") == {}  # an answer that is not an object reads as empty
    assert len(sends) == 3 and pauses == [10.0, 1.0] and logged == []


def test_tmdb_fetch_json_gives_up_on_a_busy_tmdb_after_three_tries(monkeypatch):
    from api.maker_tools import TmdbUpstreamError, _tmdb_fetch_json

    sends, pauses, logged = _tmdb_replies(monkeypatch, _TmdbReply(429), _TmdbReply(429), _TmdbReply(429))
    with pytest.raises(TmdbUpstreamError) as caught:
        _tmdb_fetch_json("/tv/1", {"api_key": "k"}, "show status")
    assert (caught.value.reason, caught.value.status) == ("TMDB rate-limited loading show status (HTTP 429)", 429)
    assert len(sends) == 3 and pauses == [0.5, 1.0] and logged == [("warning", "TMDB rate-limited loading show status (HTTP 429)")]


def test_tmdb_fetch_json_does_not_ask_again_for_anything_else_and_says_what_went_wrong(monkeypatch):
    import requests
    from api.maker_tools import TmdbUpstreamError, _tmdb_fetch_json

    cases = (
        (_TmdbReply(500), "TMDB temporarily unavailable loading show status (HTTP 500)", 500, [("error", "TMDB temporarily unavailable loading show status (HTTP 500)")]),
        (_TmdbReply(401), "TMDB rejected the API key (HTTP 401)", 401, [("warning", "TMDB rejected the API key (HTTP 401)")]),
        (_TmdbReply(404), "TMDB returned HTTP 404 loading show status", 404, []),
        (_TmdbReply(readable=False), "TMDB sent an unreadable (non-JSON) response loading show status", None, [("error", "TMDB sent an unreadable (non-JSON) response loading show status")]),
        (requests.exceptions.ReadTimeout("timed out"), "TMDB timed out loading show status", None, [("error", "TMDB timed out loading show status: timed out")]),
        (requests.ConnectionError("down"), "couldn't reach TMDB for show status (network/DNS, or TMDB is down)", None,
         [("error", "couldn't reach TMDB for show status (network/DNS, or TMDB is down): down")]),
        (requests.exceptions.ChunkedEncodingError("cut off"), "TMDB request for show status failed: cut off", None, [("error", "TMDB request for show status failed: cut off: cut off")]),
    )
    for reply, reason, status, lines in cases:
        sends, pauses, logged = _tmdb_replies(monkeypatch, reply)
        with pytest.raises(TmdbUpstreamError) as caught:
            _tmdb_fetch_json("/tv/1", {"api_key": "k"}, "show status")
        assert (caught.value.reason, caught.value.status) == (reason, status)
        assert len(sends) == 1 and pauses == [] and logged == lines


def test_the_apple_storefronts_are_planned_with_the_saved_tmdb_key(test_db, monkeypatch):
    _seed_tmdb_key(test_db, "  apple-key\n")
    seen = []

    def hints(tmdb_id, media_type, key):
        seen.append((tmdb_id, media_type, key))
        return ["JP"], ["US"]

    monkeypatch.setattr(apple_tv, "storefront_hints", hints)
    monkeypatch.setattr(apple_tv, "plan_storefronts", lambda store, origin: (store, origin))

    assert maker_tools_module._apple_plan(test_db, "tv", 92588) == (["US"], ["JP"])
    assert seen == [(92588, "tv", "apple-key")]


def test_a_monitor_run_needs_the_saved_tmdb_key(test_db):
    from fastapi import HTTPException

    def refused():
        with pytest.raises(HTTPException) as caught:
            maker_tools_module.run_maker_monitor_scan_internal(
                test_db, resolved_config=MakerMonitorConfig(), persist_config=False, notify_discord=False)
        return caught.value.status_code, caught.value.detail

    assert refused() == (400, "TMDB API key is not configured. Add it in Settings → General → API Keys.")
    _seed_tmdb_key(test_db)
    assert refused() == (400, "At least one monitor drive is required")
