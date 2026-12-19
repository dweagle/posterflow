"""TMDB's addresses, the sending of a request to its API, the reading of its answer and the rules for asking again live in services/tmdb.py. These test that file, and fail when another file goes around it."""

import inspect
import re
import threading
import time
import traceback
from pathlib import Path
from types import SimpleNamespace

import pytest
import requests

import services.rejected_keys as rejected_keys
from core import rate_limiter
from models.setting import Setting
from services import tmdb

BACKEND = Path(__file__).resolve().parent.parent
CLIENT = "services/tmdb.py"

# Lines outside the client that name a TMDB host
KNOWN_HOST_LINES = {"models/idarr.py": 1}  # a web search kept to TMDB's site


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


@pytest.mark.parametrize("saved, key", [(None, ""), ("", ""), ("   ", ""), ("abc123", "abc123"), ("  abc123 \n", "abc123")])
def test_the_saved_key_is_read_trimmed_and_is_empty_when_none_is_saved(test_db, saved, key):
    assert tmdb.saved_key(test_db) == ""  # nothing saved yet
    test_db.add(Setting(key="tmdb_api_key", value=saved))
    test_db.commit()
    assert tmdb.saved_key(test_db) == key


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


def test_no_caller_can_skip_the_wait_or_the_warning():
    assert list(inspect.signature(tmdb.get).parameters) == ["path", "params", "timeout", "session"]


def test_a_request_goes_through_the_session_it_is_given(monkeypatch):
    events = _watch(monkeypatch)

    class Session:
        def get(self, url, **kwargs):
            events.append(("session", url, kwargs))
            return SimpleNamespace(status_code=200)

    tmdb.get("/tv/1399", {"api_key": "k"}, timeout=15, session=Session())
    assert events == ["wait", ("session", "https://api.themoviedb.org/3/tv/1399", {"params": {"api_key": "k"}, "timeout": 15})]


def _kept_connections(monkeypatch, events: list) -> list:
    """Every connection opened to be kept, in order: what went over it lands in the events, and it says when it is closed."""
    opened: list = []

    class Kept:
        def __init__(self):
            self.closed = False
            opened.append(self)

        def get(self, url, **kwargs):
            events.append(("kept", opened.index(self), url, kwargs))
            return SimpleNamespace(status_code=200)

        def close(self):
            self.closed = True

        def __enter__(self):
            return self

        def __exit__(self, *failure):
            self.close()

    monkeypatch.setattr(requests, "Session", Kept)
    return opened


def test_inside_a_kept_connection_every_ask_of_the_thread_goes_over_it(monkeypatch):
    events = _watch(monkeypatch)
    opened = _kept_connections(monkeypatch, events)

    with tmdb.kept_connection():
        tmdb.get("/movie/603", {"api_key": "k"}, timeout=12)
        tmdb.get("/tv/1399", {"api_key": "k"}, timeout=12)
        assert len(opened) == 1 and not opened[0].closed
    assert opened[0].closed
    tmdb.get("/movie/604", {"api_key": "k"}, timeout=12)

    assert events == [
        "wait", ("kept", 0, "https://api.themoviedb.org/3/movie/603", {"params": {"api_key": "k"}, "timeout": 12}),
        "wait", ("kept", 0, "https://api.themoviedb.org/3/tv/1399", {"params": {"api_key": "k"}, "timeout": 12}),
        "wait", ("get", "https://api.themoviedb.org/3/movie/604", {"params": {"api_key": "k"}, "timeout": 12}),
    ]


def test_a_kept_connection_is_the_calling_threads_alone(monkeypatch):
    events = _watch(monkeypatch)
    _kept_connections(monkeypatch, events)

    with tmdb.kept_connection():
        other = threading.Thread(target=lambda: tmdb.get("/movie/603", {"api_key": "k"}, timeout=12))
        other.start()
        other.join()
    assert [event[0] for event in events if event != "wait"] == ["get"]


def test_a_session_handed_over_is_used_inside_a_kept_connection_too(monkeypatch):
    events = _watch(monkeypatch)
    _kept_connections(monkeypatch, events)

    class Session:
        def get(self, url, **kwargs):
            events.append(("session", url))
            return SimpleNamespace(status_code=200)

    with tmdb.kept_connection():
        tmdb.get("/tv/1399", {"api_key": "k"}, timeout=15, session=Session())
    assert events == ["wait", ("session", "https://api.themoviedb.org/3/tv/1399")]


def test_a_kept_connection_is_closed_when_the_work_inside_fails(monkeypatch):
    events = _watch(monkeypatch)
    opened = _kept_connections(monkeypatch, events)

    with pytest.raises(RuntimeError):
        with tmdb.kept_connection():
            raise RuntimeError("the work failed")
    tmdb.get("/movie/603", {"api_key": "k"}, timeout=12)
    assert opened[0].closed and [event[0] for event in events if event != "wait"] == ["get"]


def test_a_kept_connection_inside_another_hands_back_to_the_outer_one(monkeypatch):
    events = _watch(monkeypatch)
    opened = _kept_connections(monkeypatch, events)

    with tmdb.kept_connection():
        with tmdb.kept_connection():
            tmdb.get("/movie/1", {"api_key": "k"}, timeout=12)
        tmdb.get("/movie/2", {"api_key": "k"}, timeout=12)
        assert opened[1].closed and not opened[0].closed
    assert [event[1] for event in events if event != "wait"] == [1, 0]


def test_a_send_that_fails_is_the_callers_to_handle(monkeypatch):
    events = _watch(monkeypatch)

    def down(url, **kwargs):
        raise requests.ConnectionError("down")

    monkeypatch.setattr(requests, "get", down)
    with pytest.raises(requests.ConnectionError):
        tmdb.get("/tv/1399", {"api_key": "k"}, timeout=15)
    assert events == ["wait"]


class _Answer:
    """TMDB's answer as requests hands it over: a status, and a body that is JSON or cannot be read."""

    def __init__(self, status: int = 200, body=None, readable: bool = True):
        self.status_code, self._body, self._readable = status, body, readable

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"{self.status_code} Error for url: https://api.themoviedb.org/3/movie/603?api_key=k")

    def json(self):
        if not self._readable:
            raise requests.exceptions.JSONDecodeError("Expecting value", "<html>", 0)
        return self._body


@pytest.mark.parametrize("body", [{"id": 603, "title": "The Matrix"}, [{"iso_639_1": "en"}], None])
def test_an_answer_is_read_from_its_json_as_it_came(monkeypatch, body):
    events = _watch(monkeypatch)
    monkeypatch.setattr(requests, "get", lambda url, **kwargs: events.append(("get", url, kwargs)) or _Answer(200, body))
    assert tmdb.read("/movie/603", {"api_key": "k", "language": "en-US"}, timeout=12) == body
    assert events == ["wait", ("get", "https://api.themoviedb.org/3/movie/603", {"params": {"api_key": "k", "language": "en-US"}, "timeout": 12})]


@pytest.mark.parametrize("status", [400, 401, 404, 429, 500, 503])
def test_an_error_status_is_a_tmdb_error_with_that_status_and_the_failures_own_text(monkeypatch, status):
    events = _watch(monkeypatch)
    monkeypatch.setattr(requests, "get", lambda url, **kwargs: _Answer(status, {"status_message": "no"}))
    with pytest.raises(tmdb.TmdbError) as caught:
        tmdb.read("/movie/603", {"api_key": "k"}, timeout=12)
    assert caught.value.status == status
    assert str(caught.value) == f"{status} Error for url: https://api.themoviedb.org/3/movie/603?api_key=***"
    assert isinstance(caught.value.__cause__, requests.HTTPError)
    assert [event for event in events if event != "wait"] == ([("rejected", "tmdb", "k")] if status == 401 else [])


def test_no_answer_is_a_tmdb_error_without_a_status(monkeypatch):
    _watch(monkeypatch)

    def down(url, **kwargs):
        raise requests.ConnectionError("Max retries exceeded with url: /3/movie/603?api_key=k")

    monkeypatch.setattr(requests, "get", down)
    with pytest.raises(tmdb.TmdbError) as caught:
        tmdb.read("/movie/603", {"api_key": "k"}, timeout=12)
    assert caught.value.status is None and str(caught.value) == "Max retries exceeded with url: /3/movie/603?api_key=***"
    assert isinstance(caught.value.__cause__, requests.ConnectionError)


def test_an_answer_that_cannot_be_read_is_a_tmdb_error(monkeypatch):
    _watch(monkeypatch)
    monkeypatch.setattr(requests, "get", lambda url, **kwargs: _Answer(200, readable=False))
    with pytest.raises(tmdb.TmdbError) as caught:
        tmdb.read("/movie/603", {"api_key": "k"}, timeout=12)
    assert caught.value.status == 200 and str(caught.value).startswith("Expecting value")


def test_an_answer_is_read_through_the_session_it_is_given(monkeypatch):
    events = _watch(monkeypatch)

    class Session:
        def get(self, url, **kwargs):
            events.append(("session", url, kwargs))
            return _Answer(200, {"name": "Game of Thrones"})

    assert tmdb.read("/tv/1399", {"api_key": "k"}, timeout=15, session=Session()) == {"name": "Game of Thrones"}
    assert events == ["wait", ("session", "https://api.themoviedb.org/3/tv/1399", {"params": {"api_key": "k"}, "timeout": 15})]


def test_reading_an_answer_takes_what_sending_takes_and_a_rule_for_asking_again():
    assert list(inspect.signature(tmdb.read).parameters) == list(inspect.signature(tmdb.get).parameters) + ["retry"]


def _answers(monkeypatch, *answers) -> tuple[list, list]:
    """TMDB answers with these in turn (an exception is raised). Returns the sends made and the pauses taken."""
    left, sends, pauses = list(answers), [], []

    def fake_get(url, **kwargs):
        sends.append(url)
        answer = left.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(rate_limiter.tmdb_bucket, "acquire", lambda: None)
    monkeypatch.setattr(requests, "get", fake_get)
    monkeypatch.setattr(time, "sleep", pauses.append)
    return sends, pauses


def _busy(retry_after=None) -> _Answer:
    answer = _Answer(429)
    answer.headers = {} if retry_after is None else {"Retry-After": retry_after}
    return answer


def test_without_a_rule_a_failure_is_not_asked_again(monkeypatch):
    for failure in (_Answer(429), _Answer(503), requests.ConnectionError("down")):
        sends, pauses = _answers(monkeypatch, failure, _Answer(200, {"id": 1}))
        with pytest.raises(tmdb.TmdbError):
            tmdb.read("/movie/603", {"api_key": "k"}, timeout=12)
        assert len(sends) == 1 and pauses == []


def test_a_failure_the_rule_covers_is_asked_again_after_its_wait_and_no_more_often_than_it_allows(monkeypatch):
    rule = tmdb.Retry(sends=4, no_answer=(requests.ConnectionError,), statuses=frozenset({503}), wait=lambda tries, error: 10 * (tries + 1) + (error.status or 0))
    down = requests.ConnectionError("down")
    sends, pauses = _answers(monkeypatch, _Answer(503), down, _Answer(200, {"id": 1}))
    assert tmdb.read("/movie/603", {"api_key": "k"}, timeout=12, retry=rule) == {"id": 1}
    assert len(sends) == 3 and pauses == [513, 20]
    sends, pauses = _answers(monkeypatch, down, down, down, down, _Answer(200, {"id": 1}))
    with pytest.raises(tmdb.TmdbError) as caught:
        tmdb.read("/movie/603", {"api_key": "k"}, timeout=12, retry=rule)
    assert len(sends) == 4 and pauses == [10, 20, 30] and str(caught.value) == "down"  # the last failure is the one handed on, with no wait after it


def test_a_failure_the_rule_does_not_cover_is_handed_on_at_once(monkeypatch):
    rule = tmdb.Retry(sends=4, no_answer=(requests.exceptions.Timeout,), statuses=frozenset({503}), wait=lambda tries, error: 1.0)
    for failure, status in ((_Answer(404), 404), (_Answer(500), 500), (requests.ConnectionError("down"), None), (_Answer(200, readable=False), 200)):
        sends, pauses = _answers(monkeypatch, failure, _Answer(200, {"id": 1}))
        with pytest.raises(tmdb.TmdbError) as caught:
            tmdb.read("/movie/603", {"api_key": "k"}, timeout=12, retry=rule)
        assert caught.value.status == status and len(sends) == 1 and pauses == []


@pytest.mark.parametrize("header, seconds", [("7", 7.0), ("0.5", 0.5), (None, None), ("soon", None)])
def test_an_error_says_how_long_tmdb_asked_to_wait(monkeypatch, header, seconds):
    _answers(monkeypatch, _busy(header))
    with pytest.raises(tmdb.TmdbError) as caught:
        tmdb.read("/movie/603", {"api_key": "k"}, timeout=12)
    assert caught.value.retry_after == seconds


def _error(status=None, cause=None, retry_after=None) -> tmdb.TmdbError:
    error = tmdb.TmdbError("failed", status=status, retry_after=retry_after)
    error.__cause__ = cause
    return error


def test_the_maker_tools_rule_asks_again_only_when_tmdb_is_busy():
    rule = tmdb.RETRY_WHEN_BUSY
    assert rule.sends == 3
    assert [status for status in range(100, 600) if rule.covers(_error(status))] == [429]
    assert not rule.covers(_error(cause=requests.exceptions.ReadTimeout())) and not rule.covers(_error(cause=requests.ConnectionError()))
    # As long as TMDB asks, at least half a second more each time, 10 seconds at most
    assert [rule.wait(tries, _error(429)) for tries in (0, 1)] == [0.5, 1.0]
    assert [rule.wait(tries, _error(429, retry_after=asked)) for tries, asked in ((0, 3.0), (1, 0.2), (0, 60.0), (1, 0.0))] == [3.0, 1.0, 10.0, 1.0]


def test_the_idarr_run_rule_also_asks_again_when_tmdb_is_not_reached_or_is_down():
    rule = tmdb.RETRY_IN_A_RUN
    assert rule.sends == 3
    assert [status for status in range(100, 600) if rule.covers(_error(status))] == [429, 500, 502, 503, 504]
    assert rule.covers(_error(cause=requests.exceptions.ReadTimeout())) and rule.covers(_error(cause=requests.exceptions.ConnectTimeout()))
    assert rule.covers(_error(cause=requests.ConnectionError())) and rule.covers(_error(cause=requests.exceptions.SSLError()))
    assert not rule.covers(_error(cause=requests.exceptions.ChunkedEncodingError())) and not rule.covers(_error(cause=ValueError()))
    assert [rule.wait(tries, _error(429, retry_after=30.0)) for tries in (0, 1)] == [0.5, 1.0]  # whatever TMDB asks


def test_an_idarr_run_and_the_collection_lookups_take_tmdb_to_be_down_after_the_same_failures_in_a_row():
    from services.idarr_runner import IdarrRunner

    assert IdarrRunner.TMDB_ABORT_AFTER_CONSECUTIVE_FAILURES == tmdb.DOWN_AFTER_FAILURES_IN_A_ROW == 8


def test_the_artwork_finder_rule_asks_again_after_any_failed_send_and_any_error_status_but_a_404():
    rule = tmdb.RETRY_UNLESS_MISSING
    assert rule.sends == 3
    assert [status for status in range(100, 600) if not rule.covers(_error(status))] == [*range(100, 400), 404]
    assert rule.covers(_error(cause=requests.exceptions.ReadTimeout())) and rule.covers(_error(cause=requests.ConnectionError()))
    assert rule.covers(_error(cause=requests.exceptions.ChunkedEncodingError())) and not rule.covers(_error(cause=ValueError()))
    assert [rule.wait(tries, _error(status)) for tries, status in ((0, 500), (1, 401), (0, None), (1, None))] == [0.5, 1.0, 0.5, 1.0]
    # A busy TMDB is given as long as it asks, between 1 and 10 seconds, and 2 when it names none
    assert [rule.wait(tries, _error(429, retry_after=asked)) for tries, asked in ((0, None), (1, None), (0, 3.0), (1, 0.0), (0, 60.0))] == [2.0, 2.0, 3.0, 1.0, 10.0]


KEY = "s3cret"
ASKED = {"api_key": KEY, "language": "en-US"}
ADDRESS = f"https://api.themoviedb.org/3/movie/603?api_key={KEY}&language=en-US"


def _real_answer(status: int, reason: str) -> requests.Response:
    """An answer of the requests library's own kind, as it would come back for ADDRESS."""
    answer = requests.Response()
    answer.status_code, answer.reason, answer.url = status, reason, ADDRESS
    return answer


def _no_connection(url, **kwargs):
    """Fail the way the requests library does when nothing answers: its error wraps a lower one, and both name the address."""
    text = f"Max retries exceeded with url: /3/movie/603?api_key={KEY}&language=en-US (Caused by NameResolutionError)"
    try:
        raise OSError(text)
    except OSError as lower:
        raise requests.ConnectionError(lower)


@pytest.mark.parametrize("status, text", [
    (401, "401 Client Error: Unauthorized for url: https://api.themoviedb.org/3/movie/603?api_key=***&language=en-US"),
    (503, "503 Server Error: Service Unavailable for url: https://api.themoviedb.org/3/movie/603?api_key=***&language=en-US"),
])
def test_the_key_is_kept_out_of_the_text_of_an_error_status(monkeypatch, status, text):
    events = _watch(monkeypatch)
    monkeypatch.setattr(requests, "get", lambda url, **kwargs: _real_answer(status, text.split(": ")[1].split(" for url")[0]))
    answer = tmdb.get("/movie/603", ASKED, timeout=12)
    with pytest.raises(requests.HTTPError) as caught:
        answer.raise_for_status()
    assert str(caught.value) == text
    assert [event for event in events if event != "wait"] == ([("rejected", "tmdb", KEY)] if status == 401 else [])  # the warning still knows which key
    with pytest.raises(tmdb.TmdbError) as caught:
        tmdb.read("/movie/603", ASKED, timeout=12)
    assert str(caught.value) == text and KEY not in "".join(traceback.format_exception(caught.value))


def test_the_key_is_kept_out_of_the_text_of_a_send_that_fails(monkeypatch):
    _watch(monkeypatch)
    monkeypatch.setattr(requests, "get", _no_connection)
    text = "Max retries exceeded with url: /3/movie/603?api_key=***&language=en-US (Caused by NameResolutionError)"
    with pytest.raises(requests.ConnectionError) as caught:  # still the library's own kind of error
        tmdb.get("/movie/603", ASKED, timeout=12)
    assert str(caught.value) == text and KEY not in repr(caught.value)
    assert KEY not in "".join(traceback.format_exception(caught.value))  # nor in the error under it, when printed
    with pytest.raises(tmdb.TmdbError) as caught:
        tmdb.read("/movie/603", ASKED, timeout=12)
    assert str(caught.value) == text and KEY not in "".join(traceback.format_exception(caught.value))


def test_the_key_is_blanked_in_the_address_an_answer_carries(monkeypatch):
    _watch(monkeypatch)
    monkeypatch.setattr(requests, "get", lambda url, **kwargs: _real_answer(200, "OK"))
    assert tmdb.get("/movie/603", ASKED, timeout=12).url == ADDRESS.replace(KEY, "***")


@pytest.mark.parametrize("fails", ["send", "status", "body"])
def test_the_key_is_kept_out_of_the_text_of_a_failed_read_whatever_failed(monkeypatch, fails):
    def refuse(*args, **kwargs):
        raise OSError(f"cannot reach {ADDRESS}")

    answer = SimpleNamespace(status_code=200, raise_for_status=lambda: None, json=lambda: {})
    if fails == "send":
        answer = refuse
    else:
        setattr(answer, {"status": "raise_for_status", "body": "json"}[fails], refuse)
    _watch(monkeypatch)
    monkeypatch.setattr(requests, "get", (lambda url, **kwargs: answer) if fails != "send" else answer)
    with pytest.raises(tmdb.TmdbError) as caught:
        tmdb.read("/movie/603", ASKED, timeout=12)
    assert str(caught.value) == f"cannot reach {ADDRESS.replace(KEY, '***')}"


def test_a_find_asks_one_address_with_the_service_the_id_is_from():
    assert tmdb.find_request("imdb", "tt1375666") == ("/find/tt1375666", {"external_source": "imdb_id"})
    assert tmdb.find_request("tvdb", 121361) == ("/find/121361", {"external_source": "tvdb_id"})


def test_a_title_is_found_by_its_imdb_id_when_it_has_one():
    assert tmdb.id_to_find_by("tt1375666", 121361) == ("imdb", "tt1375666")
    assert tmdb.id_to_find_by(None, 121361) == tmdb.id_to_find_by("", 121361) == ("tvdb", 121361)


MOVIE, SHOW = {"id": 27205, "title": "Inception"}, {"id": 1399, "name": "Game of Thrones"}


def _find_answer(movies, shows) -> dict:
    return {"movie_results": movies, "tv_results": shows, "person_results": [{"id": 5, "name": "Someone"}]}


@pytest.mark.parametrize("movies, shows, kind, found", [
    ([MOVIE, {"id": 2}], [SHOW], "movie", MOVIE),  # the first of its kind
    ([MOVIE], [SHOW, {"id": 2}], "tv", SHOW),
    ([], [SHOW], "movie", None),  # another kind is no answer
    ([MOVIE], [], "tv", None),
    ([MOVIE], [SHOW], "person", None),  # only movies and shows are found
    (["not a title"], [SHOW], "movie", None),  # a first hit that is no title is nothing found
    ({"id": 1}, "x", "tv", None),  # lists only
    ({"id": 1}, [SHOW], "movie", None),
    (None, None, "movie", None),
])
def test_the_first_title_of_the_wanted_kind_is_the_one_found(movies, shows, kind, found):
    assert tmdb.first_found(_find_answer(movies, shows), kind) is found


@pytest.mark.parametrize("movies, shows, wanted, kind, found", [
    ([MOVIE, {"id": 2}], [SHOW], "movie", "movie", MOVIE),  # the wanted kind comes first
    ([MOVIE], [SHOW, {"id": 2}], "tv", "tv", SHOW),
    ([], [SHOW], "movie", "tv", SHOW),  # none of it: the first of the other kind, said to be the kind it is
    ([MOVIE], [], "tv", "movie", MOVIE),
    ([MOVIE], [SHOW], "person", "movie", MOVIE),  # what is neither is looked for among the movies, then the shows
    ([], [SHOW], "person", "tv", SHOW),
    ([], [], "movie", None, None),
    (["not a title"], [SHOW], "movie", None, None),  # a first hit that is no title is nothing found
    (None, None, "movie", None, None),
    ({"id": 1}, "x", "tv", None, None),  # lists only
    ({"id": 1}, [SHOW], "movie", "tv", SHOW),
])
def test_the_first_title_of_any_kind_is_found_with_the_kind_it_is(movies, shows, wanted, kind, found):
    found_kind, hit = tmdb.first_found_of_any_kind(_find_answer(movies, shows), wanted)
    assert found_kind == kind and hit is found


@pytest.mark.parametrize("answer", [None, [], "", {"status_message": "no"}, [MOVIE]])
def test_an_answer_that_is_no_find_answer_has_nothing_found(answer):
    assert tmdb.first_found(answer, "movie") is None and tmdb.first_found_of_any_kind(answer, "movie") == (None, None)


def test_a_titles_other_ids_are_asked_for_under_the_kind_tmdb_has_it_as():
    assert tmdb.other_ids_path("movie", 603) == "/movie/603/external_ids"
    assert tmdb.other_ids_path("tv", "1399") == "/tv/1399/external_ids"
    # The same name adds them to a title's own answer
    assert tmdb.OTHER_IDS == "external_ids"


@pytest.mark.parametrize("answer, ids", [
    ({"imdb_id": "tt0944947", "tvdb_id": 121361}, ("tt0944947", 121361)),
    ({"imdb_id": "tt1375666"}, ("tt1375666", None)),  # a movie has no TVDB id
    ({"imdb_id": None, "tvdb_id": None}, (None, None)),
    ({"imdb_id": "", "tvdb_id": 0}, (None, None)),  # an empty one is none
    ({"imdb_id": "   ", "tvdb_id": -5}, (None, None)),
    ({"imdb_id": " tt0944947 ", "tvdb_id": "121361"}, ("tt0944947", 121361)),  # tidied: trimmed, digits read as the number
    ({"imdb_id": 944947, "tvdb_id": "12a"}, (None, None)),
    ({"imdb_id": "tt0944947", "tvdb_id": True}, ("tt0944947", None)),
    ({"imdb_id": "tt0944947", "tvdb_id": 121361.0}, ("tt0944947", None)),
    (None, (None, None)),
    ([{"imdb_id": "tt0944947"}], (None, None)),
])
def test_a_titles_other_ids_are_read_by_one_rule(answer, ids):
    assert tmdb.other_ids(answer) == ids


SEARCHED_KINDS = ("movie", "tv", "multi", "collection", "person", "keyword", "company")


@pytest.mark.parametrize("kind", SEARCHED_KINDS)
def test_a_search_asks_the_kinds_own_address_for_a_name(kind):
    assert tmdb.search_request(kind, "Heat") == (f"/search/{kind}", {"query": "Heat"})


@pytest.mark.parametrize("kind, year_param", [("movie", "year"), ("tv", "first_air_date_year"), ("multi", "year")])
def test_a_search_for_movies_or_shows_is_kept_to_the_year_it_is_given(kind, year_param):
    assert tmdb.search_request(kind, "Heat", 1995) == (f"/search/{kind}", {"query": "Heat", year_param: 1995})
    assert tmdb.search_request(kind, "Heat", "1995") == (f"/search/{kind}", {"query": "Heat", year_param: "1995"})  # sent as it came
    for no_year in (None, 0, ""):
        assert tmdb.search_request(kind, "Heat", no_year) == (f"/search/{kind}", {"query": "Heat"})


@pytest.mark.parametrize("kind", ["collection", "person", "keyword", "company"])
def test_a_search_for_another_kind_is_never_kept_to_a_year(kind):
    assert tmdb.search_request(kind, "Heat", 1995) == (f"/search/{kind}", {"query": "Heat"})


def test_what_else_a_search_is_given_is_sent_as_it_is_between_the_name_and_the_year():
    _path, asked = tmdb.search_request("movie", "Heat", 1995, include_adult="false", page=1)
    assert list(asked.items()) == [("query", "Heat"), ("include_adult", "false"), ("page", 1), ("year", 1995)]


def test_a_search_in_a_year_is_followed_by_one_without_the_year():
    assert tmdb.search_requests("tv", "Heat", 1995, page=1) == [
        ("/search/tv", {"query": "Heat", "page": 1, "first_air_date_year": 1995}),
        ("/search/tv", {"query": "Heat", "page": 1}),
    ]
    assert tmdb.search_requests("movie", "Heat", page=1) == [("/search/movie", {"query": "Heat", "page": 1})]  # no year: one search
    assert tmdb.search_requests("collection", "Heat", 1995) == [("/search/collection", {"query": "Heat"})]  # a kind without a year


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
    assert found == KNOWN_HOST_LINES, f"TMDB's addresses are built in {CLIENT}: ask its API with tmdb.read, and use tmdb.image_url and tmdb.page_url"


def test_no_frontend_file_names_a_tmdb_address_but_its_own_master():
    source = BACKEND.parent / "frontend" / "src"
    found = sorted(
        path.relative_to(source).as_posix()
        for path in source.rglob("*.ts*")
        if re.search(r"https?://[\w.-]*(?:themoviedb|tmdb)\.org", path.read_text())
    )
    assert found == ["utils/tmdb.ts"], "The frontend builds TMDB's addresses with the helpers in frontend/src/utils/tmdb.ts"


def test_no_other_file_puts_a_tmdb_address_together_itself():
    assert not _lines_with(r"\bTMDB_(?:API|IMAGES|SITE)\b"), f"Use tmdb.read, tmdb.image_url and tmdb.page_url from {CLIENT}"


def test_only_the_client_waits_on_the_tmdb_rate_limit_and_notes_a_rejected_tmdb_key():
    found = _lines_with(r"\btmdb_bucket\b|\bnote_tmdb_response\b")
    assert found == {"core/rate_limiter.py": 1, "services/rejected_keys.py": 1}, f"A request to TMDB's API is sent with tmdb.read in {CLIENT}"


def test_no_other_file_reads_a_tmdb_answer_itself():
    found = _lines_with(r"\btmdb(?:_service)?\.get\(.*\btimeout=")
    assert not found, f"Ask TMDB with tmdb.read in {CLIENT}: it reads the answer, asks again by the rule it is given and reports a failure as tmdb.TmdbError"


def test_no_other_file_asks_a_find_or_reads_its_answer_itself():
    found = _lines_with(r"/find/|\bexternal_source\b|\b(?:movie|tv)_results\b")
    assert not found, f"Use tmdb.find_request, tmdb.id_to_find_by and tmdb.first_found from {CLIENT}"


def test_no_other_file_spells_out_where_a_titles_other_ids_are():
    found = _lines_with(r"""/external_ids\b|["']external_ids\b""")
    assert not found, f"Use tmdb.other_ids_path and tmdb.OTHER_IDS from {CLIENT}"


def test_no_other_file_reads_a_titles_other_ids_itself():
    found = _lines_with(r"""\bext\w*(?:\.get\(|\[)\s*["'](?:imdb|tvdb)_id\b""")
    assert not found, f"Read the answer with tmdb.other_ids from {CLIENT}"


def test_no_other_file_spells_out_a_search_or_the_year_it_is_kept_to():
    kinds = "|".join(SEARCHED_KINDS)
    found = _lines_with(rf"""["']/search/(?:\{{|{kinds})|\bfirst_air_date_year\b|\bprimary_release_year\b""")
    assert not found, f"Use tmdb.search_request, or tmdb.search_requests to search again without the year, from {CLIENT}"


def test_no_other_file_reads_or_saves_the_tmdb_key_itself():
    found = _lines_with(r"""(?:get_setting(?:_value)?|upsert_setting)\([^)]*["']tmdb_api_key["']|\bSETTING_TMDB_API_KEY\b""")
    assert not found, f"Read the saved key with tmdb.saved_key, and save it under tmdb.KEY_SETTING, from {CLIENT}"


def test_no_other_file_blanks_the_tmdb_key_itself():
    assert not _lines_with(r"api_key=(?:\[\^|\*\*\*)"), f"The text of a tmdb.TmdbError comes with the key blanked, in {CLIENT}"
