"""TMDB's addresses and the sending of a request to its API live in services/tmdb.py. These test that file, and fail when another file goes around it."""

import re
from pathlib import Path
from types import SimpleNamespace

import pytest
import requests

import services.rejected_keys as rejected_keys
from core import rate_limiter
from services import tmdb

BACKEND = Path(__file__).resolve().parent.parent
CLIENT = "services/tmdb.py"

# Lines outside the client that name a TMDB host
KNOWN_HOST_LINES = {"models/idarr.py": 1}  # a web search kept to TMDB's site
# Calls that do not wait on the shared rate limit. A new caller should wait like the rest.
KNOWN_UNLIMITED_CALLS = {
    "api/asset_manager.py": 4,
    "api/idarr.py": 5,
    "services/asset_renamer.py": 1,
    "services/match_report.py": 2,
    "services/overlays/lookups.py": 1,
    "services/overlays/metadata.py": 1,  # it paces itself
}
# Calls that do not warn about a rejected key
KNOWN_CALLS_WITHOUT_KEY_NOTE = {"services/overlays/lookups.py": 1, "services/overlays/metadata.py": 1}
# A call to the client, under either name it is imported by
CALL = r"(?<![\w.])tmdb(?:_service)?\.get\("


def _lines_with(pattern: str) -> dict[str, int]:
    """How many lines of each backend file, the client aside, the pattern is found in."""
    found: dict[str, int] = {}
    for path in sorted(BACKEND.rglob("*.py")):
        relative = path.relative_to(BACKEND)
        if relative.parts[0] in ("tests", "alembic") or relative.as_posix() == CLIENT:
            continue
        lines = sum(1 for line in path.read_text().splitlines() if re.search(pattern, line))
        if lines:
            found[relative.as_posix()] = lines
    return found


def _watch(monkeypatch, status: int = 200) -> list:
    """What a request does, in order: the wait on the rate limit, the send, a rejected key noted."""
    events: list = []

    def fake_get(url, **kwargs):
        events.append(("get", url, kwargs))
        return SimpleNamespace(status_code=status)

    monkeypatch.setattr(rate_limiter.tmdb_bucket, "acquire", lambda: events.append("wait"))
    monkeypatch.setattr(rejected_keys, "warn_rejected_key", lambda source, key, **kwargs: events.append(("rejected", source, key)))
    monkeypatch.setattr(requests, "get", fake_get)
    return events


def test_a_request_waits_its_turn_goes_to_the_api_and_comes_back_as_it_is(monkeypatch):
    events = _watch(monkeypatch)
    answer = tmdb.get("/movie/603", {"api_key": "k", "language": "en-US"}, timeout=12)
    assert events == ["wait", ("get", "https://api.themoviedb.org/3/movie/603", {"params": {"api_key": "k", "language": "en-US"}, "timeout": 12})]
    assert answer.status_code == 200


def test_a_rejected_key_is_noted_with_the_key_that_was_sent(monkeypatch):
    events = _watch(monkeypatch, status=401)
    answer = tmdb.get("/movie/603", {"api_key": "bad", "language": "en-US"}, timeout=5)
    assert events[-1] == ("rejected", "tmdb", "bad") and len(events) == 3
    assert answer.status_code == 401  # what to do about it stays with the caller


@pytest.mark.parametrize("status", [200, 404, 429, 500])
def test_only_a_refusal_of_the_key_is_noted(monkeypatch, status):
    events = _watch(monkeypatch, status=status)
    tmdb.get("/movie/603", {"api_key": "k"}, timeout=5)
    assert [event for event in events if event[0] == "rejected"] == []


def test_a_caller_can_skip_the_wait(monkeypatch):
    events = _watch(monkeypatch, status=401)
    tmdb.get("/movie/603", {"api_key": "bad"}, timeout=5, limited=False)
    assert [event if event == "wait" else event[0] for event in events] == ["get", "rejected"]


def test_a_caller_can_skip_the_note_of_a_rejected_key(monkeypatch):
    events = _watch(monkeypatch, status=401)
    tmdb.get("/movie/603", {"api_key": "bad"}, timeout=5, note_key=False)
    assert [event if event == "wait" else event[0] for event in events] == ["wait", "get"]


def test_a_request_goes_through_the_session_it_is_given(monkeypatch):
    events = _watch(monkeypatch)

    class Session:
        def get(self, url, **kwargs):
            events.append(("session", url, kwargs))
            return SimpleNamespace(status_code=200)

    tmdb.get("/tv/1399", {"api_key": "k"}, timeout=15, session=Session())
    assert events == ["wait", ("session", "https://api.themoviedb.org/3/tv/1399", {"params": {"api_key": "k"}, "timeout": 15})]


def test_a_send_that_fails_is_the_callers_to_handle(monkeypatch):
    events = _watch(monkeypatch)

    def down(url, **kwargs):
        raise requests.ConnectionError("down")

    monkeypatch.setattr(requests, "get", down)
    with pytest.raises(requests.ConnectionError):
        tmdb.get("/tv/1399", {"api_key": "k"}, timeout=15)
    assert events == ["wait"]


def test_image_and_page_addresses():
    assert tmdb.image_url("/abc.jpg") == "https://image.tmdb.org/t/p/original/abc.jpg"
    assert tmdb.image_url("/abc.jpg", "w185") == "https://image.tmdb.org/t/p/w185/abc.jpg"
    assert tmdb.page_url("tv", 1399) == "https://www.themoviedb.org/tv/1399"
    assert tmdb.page_url("collection", "86311") == "https://www.themoviedb.org/collection/86311"


def test_a_list_address_is_checked_against_one_pattern():
    assert tmdb.TMDB_LIST.pattern == r"^https://www\.themoviedb\.org/list/\d+$"  # the Overlays page checks what is typed against this
    assert tmdb.TMDB_LIST_EXAMPLE == "https://www.themoviedb.org/list/12345" and tmdb.TMDB_LIST.fullmatch(tmdb.TMDB_LIST_EXAMPLE)


@pytest.mark.parametrize("typed, kept", [
    ("8504994", "https://www.themoviedb.org/list/8504994"),
    (" 8504994 ", "https://www.themoviedb.org/list/8504994"),
    ("https://www.themoviedb.org/list/8504994", "https://www.themoviedb.org/list/8504994"),
    ("http://themoviedb.org/list/77-my-list?x=1", "https://www.themoviedb.org/list/77"),
    ("HTTPS://WWW.THEMOVIEDB.ORG/list/77/", "https://www.themoviedb.org/list/77"),
    ("https://example.com/list/77", "https://example.com/list/77"),
    ("", ""),
])
def test_a_list_is_kept_as_its_address_from_that_or_from_its_number(typed, kept):
    assert tmdb.tmdb_list_address(typed) == kept


def test_no_other_file_names_a_tmdb_address():
    found = _lines_with(r"themoviedb\.org|tmdb\.org")
    assert found == KNOWN_HOST_LINES, f"TMDB's addresses are built in {CLIENT}: send to its API with tmdb.get, and use tmdb.image_url and tmdb.page_url"


def test_only_the_client_waits_on_the_tmdb_rate_limit_and_notes_a_rejected_tmdb_key():
    found = _lines_with(r"\btmdb_bucket\b|\bnote_tmdb_response\b")
    assert found == {"core/rate_limiter.py": 1, "services/rejected_keys.py": 1}, f"A request to TMDB's API is sent with tmdb.get in {CLIENT}"


def test_the_calls_that_skip_the_shared_rate_limit_are_the_known_ones():
    found = _lines_with(CALL + r".*\blimited=False")
    assert found == KNOWN_UNLIMITED_CALLS, "A new TMDB call should wait on the shared rate limit like the rest"


def test_the_calls_that_do_not_note_a_rejected_key_are_the_known_ones():
    found = _lines_with(CALL + r".*\bnote_key=False")
    assert found == KNOWN_CALLS_WITHOUT_KEY_NOTE, "A new TMDB call should warn about a rejected key like the rest"


def test_every_call_to_the_client_is_on_one_line():
    """The two guards above read a call's line, so a call split over lines would slip past them."""
    assert not _lines_with(CALL + r"[^)]*$")
