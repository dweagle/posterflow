"""How the maker tools read TMDB: what a failed read says, when it is asked again, and what the short-lived cache keeps."""
from unittest.mock import MagicMock, patch

import pytest
import requests

from services import maker_tmdb


# ---------------------------------------------------------------- the short-lived cache

def test_a_read_given_no_cache_time_is_asked_every_time():
    """The monitor must see fresh air dates, so its fetches pass no cache_ttl."""
    calls = []

    def counting_get(*args, **kwargs):
        calls.append(1)
        resp = MagicMock()
        resp.status_code = 200
        resp.json.return_value = {"name": "Show"}
        return resp

    with patch("services.tmdb.requests.get", side_effect=counting_get):
        maker_tmdb.fetch_json("/tv/1", {"api_key": "k"}, "show status")
        maker_tmdb.fetch_json("/tv/1", {"api_key": "k"}, "show status")

    assert len(calls) == 2


def test_cache_key_ignores_the_api_key():
    a = maker_tmdb._cache_key("https://x/y", {"api_key": "one", "language": "en-US"})
    b = maker_tmdb._cache_key("https://x/y", {"api_key": "two", "language": "en-US"})
    assert a == b


# ---------------------------------------------------------------- a rejected key, and a key in a failure's text

def test_fetch_json_warns_once_about_a_rejected_key():
    import services.rejected_keys as rk

    rk._logged_at.clear()
    lines = []
    resp = MagicMock()
    resp.status_code = 401
    resp.raise_for_status.side_effect = requests.HTTPError("401 Error")  # as the requests library does
    with patch("services.tmdb.requests.get", return_value=resp), \
         patch("services.rejected_keys.log_warning", side_effect=lambda tag, msg, **kw: lines.append(msg)):
        for _ in range(2):
            with pytest.raises(maker_tmdb.TmdbUpstreamError):
                maker_tmdb.fetch_json("/tv/1", {"api_key": "k"}, "show status")

    assert len(lines) == 1
    assert lines[0].startswith("TMDB rejected the API key.")


def test_fetch_json_keeps_the_key_out_of_the_log_when_tmdb_is_not_reached(monkeypatch):
    logged = []
    failure = "Max retries exceeded with url: /3/tv/1?api_key=s3cret (Caused by NameResolutionError)"
    monkeypatch.setattr(maker_tmdb, "log_error", lambda tag, text, **context: logged.append(text))
    with patch("services.tmdb.requests.get", side_effect=requests.ConnectionError(failure)), pytest.raises(maker_tmdb.TmdbUpstreamError):
        maker_tmdb.fetch_json("/tv/1", {"api_key": "s3cret"}, "show status")
    assert logged == ["couldn't reach TMDB for show status (network/DNS, or TMDB is down): " + failure.replace("s3cret", "***")]


# ---------------------------------------------------------------- when a read is asked again, and what a failure says

class _TmdbReply:
    """TMDB's answer as the requests library hands it over."""

    def __init__(self, status=200, body=None, headers=None, readable=True):
        self.status_code, self._body, self.headers, self._readable = status, body, headers or {}, readable

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"{self.status_code} Error", response=self)

    def json(self):
        if not self._readable:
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

    monkeypatch.setattr("services.tmdb.requests.get", fake_get)
    monkeypatch.setattr("core.rate_limiter.tmdb_bucket.acquire", lambda: None)  # its own waits are not the pauses looked at here
    monkeypatch.setattr("services.tmdb.time.sleep", pauses.append)
    monkeypatch.setattr(maker_tmdb, "log_error", lambda tag, text, **context: logged.append(("error", text)))
    monkeypatch.setattr(maker_tmdb, "log_warning", lambda tag, text, **context: logged.append(("warning", text)))
    return sends, pauses, logged


def test_fetch_json_asks_again_when_tmdb_is_busy_waiting_as_long_as_it_asks(monkeypatch):
    sends, pauses, logged = _tmdb_replies(monkeypatch, _TmdbReply(429, headers={"Retry-After": "3"}), _TmdbReply(429), _TmdbReply(body={"id": 1}))
    assert maker_tmdb.fetch_json("/tv/1", {"api_key": "k"}, "show status") == {"id": 1}
    assert len(sends) == 3 and pauses == [3.0, 1.0] and logged == []
    sends, pauses, logged = _tmdb_replies(monkeypatch, _TmdbReply(429, headers={"Retry-After": "60"}), _TmdbReply(429, headers={"Retry-After": "soon"}), _TmdbReply(body=["a"]))
    assert maker_tmdb.fetch_json("/tv/1", {"api_key": "k"}, "show status") == {}  # an answer that is not an object reads as empty
    assert len(sends) == 3 and pauses == [10.0, 1.0] and logged == []


def test_fetch_json_gives_up_on_a_busy_tmdb_after_three_tries(monkeypatch):
    sends, pauses, logged = _tmdb_replies(monkeypatch, _TmdbReply(429), _TmdbReply(429), _TmdbReply(429))
    with pytest.raises(maker_tmdb.TmdbUpstreamError) as caught:
        maker_tmdb.fetch_json("/tv/1", {"api_key": "k"}, "show status")
    assert (caught.value.reason, caught.value.status) == ("TMDB rate-limited loading show status (HTTP 429)", 429)
    assert len(sends) == 3 and pauses == [0.5, 1.0] and logged == [("warning", "TMDB rate-limited loading show status (HTTP 429)")]


def test_fetch_json_does_not_ask_again_for_anything_else_and_says_what_went_wrong(monkeypatch):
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
        with pytest.raises(maker_tmdb.TmdbUpstreamError) as caught:
            maker_tmdb.fetch_json("/tv/1", {"api_key": "k"}, "show status")
        assert (caught.value.reason, caught.value.status) == (reason, status)
        assert len(sends) == 1 and pauses == [] and logged == lines


# ---------------------------------------------------------------- a title's other ids

def test_other_ids_are_read_with_their_own_short_timeout():
    with patch("services.tmdb.requests.get", return_value=_TmdbReply(body={"imdb_id": "tt1", "tvdb_id": 7})) as get:
        assert maker_tmdb.fetch_other_ids(603, "movie", "k") == ("tt1", 7)
    assert get.call_args[0] == ("https://api.themoviedb.org/3/movie/603/external_ids",)
    assert get.call_args[1] == {"params": {"api_key": "k"}, "timeout": 8}


def test_other_ids_are_read_by_the_clients_rule():
    cases = [  # what TMDB gives -> the IMDb id and the TVDB id read from it
        ({"imdb_id": " tt1375666 ", "tvdb_id": "121361"}, ("tt1375666", 121361)),
        ({"imdb_id": "", "tvdb_id": 0}, (None, None)),
    ]
    for other_ids, read in cases:
        with patch("services.tmdb.requests.get", return_value=_TmdbReply(body=other_ids)):
            assert maker_tmdb.fetch_other_ids(603, "movie", "k") == read
