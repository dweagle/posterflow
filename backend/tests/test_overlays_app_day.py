"""The overlay code counts its days from the app's timezone, not the host's."""
import ast
import io
import json
import zipfile
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from services.overlays import sharing
from services.overlays.base import ItemContext
from services.overlays.config import normalize_config
from services.overlays.finales import FinaleLookup
from services.overlays.registry import get_type
from services.overlays.rules import rule_holds
from services.overlays.server import FRAME_NEW_DAYS, FRAME_RECHECK_DAYS, ServerOverlayEngine

# Late evening in a zone far ahead, on a day years from the host's own
APP_NOW = datetime(2031, 5, 5, 23, 30, tzinfo=ZoneInfo("Pacific/Kiritimati"))
APP_DAY = APP_NOW.date()
OVERLAY_CODE = Path(__file__).resolve().parents[1] / "services" / "overlays"


@pytest.fixture(autouse=True)
def app_clock(monkeypatch):
    monkeypatch.setattr("core.app_timezone.now_in_app_tz", lambda: APP_NOW)


def _iso(days: int) -> str:
    return (APP_DAY + timedelta(days=days)).isoformat()


def _ctx(kind="show", **more):
    return ItemContext(media_type=kind, title="Show", year=2010, tmdb_id=1, tvdb_id=1, imdb_id=None, season_number=None, rel_path="srv|Show", **more)


def test_the_status_badge_reads_today_from_the_apps_day():
    status = get_type("status")
    options = status.default_options()

    def badge(kind="show", **tmdb):
        return status.resolve(_ctx(kind), options, {"tmdb": tmdb})

    running = {"status": "Returning Series", "first_air_date": "2010-01-01"}
    assert badge(**running, next_episode_to_air={"air_date": _iso(0)}).text == "AIRING TODAY"
    # Not for an episode of the day after, nor for one of the day before
    assert badge(**running, next_episode_to_air={"air_date": _iso(1)}).text != "AIRING TODAY"
    assert badge(**running, next_episode_to_air={"air_date": _iso(-1)}).text != "AIRING TODAY"
    assert badge(status="Planned", first_air_date=_iso(1)).key == "upcoming"
    assert badge(status="Returning Series", first_air_date=_iso(0)).key == "new"
    assert badge("movie", release_date=_iso(0)).key == "new_release"
    assert badge("movie", release_date=_iso(1)) is None


def test_a_rule_on_a_date_counts_its_days_from_the_apps_day():
    def released(days_ago, op="within", value=7):
        return rule_holds({"field": "released", "op": op, "value": value}, _ctx("movie", release_date=_iso(-days_ago)), {})

    assert released(0) and released(7) and not released(8)
    assert not released(-1)  # out tomorrow
    assert released(8, "older") and not released(7, "older")


def test_an_episode_on_a_frame_is_new_and_asked_again_by_the_apps_day():
    def due(aired_days_ago, asked_days_ago):
        return ServerOverlayEngine._frame_ask_due(_ctx(release_date=_iso(-aired_days_ago)), {"frame_asked": _iso(-asked_days_ago)})

    assert due(FRAME_NEW_DAYS, 0) and not due(FRAME_NEW_DAYS + 1, 0)
    assert not due(400, FRAME_RECHECK_DAYS - 1) and due(400, FRAME_RECHECK_DAYS)


def test_a_finale_has_aired_by_the_apps_day():
    def last_aired(final_episode_in_days):
        episodes = [{"seasonNumber": 1, "number": 9, "aired": _iso(-7)}, {"seasonNumber": 1, "number": 10, "aired": _iso(final_episode_in_days), "finaleType": "season"}]
        return FinaleLookup([], ("key", ""), tvdb_get=lambda path, params: {"episodes": episodes}).finales(tvdb_id=5, tmdb_id=None)["last"]["episode"]

    assert (last_aired(0), last_aired(1)) == (10, 9)


def test_an_export_is_stamped_with_the_apps_day():
    config = normalize_config({"enabled": True, "types": {"status": {"enabled": True, "overlays": [{"name": "Status"}]}}})
    data, _names = sharing.build_export(config, [("status", 0)])
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        assert json.loads(zf.read(sharing.MANIFEST))["created"] == APP_DAY.isoformat()


def test_no_overlay_code_reads_the_hosts_clock_for_its_day():
    """`date.today()` and a `datetime.now()` with no zone give the host's day."""
    found = []
    for path in sorted(OVERLAY_CODE.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in ("today", "now", "utcnow") and not node.args and not node.keywords:
                found.append(f"{path.relative_to(OVERLAY_CODE)}:{node.lineno}")
    assert found == []
