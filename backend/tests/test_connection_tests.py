"""The Test buttons and the library lists of Settings and the Setup Wizard: what they ask an outside server
and what they answer, field for field."""

import json

import httpx
import pytest

from models.setting import upsert_setting
from util.media_server.types import MediaServerLibrary

SERVER = "http://server.local"


class _Answer:
    def __init__(self, status_code: int = 200, body: dict | None = None):
        self.status_code = status_code
        self._body = body or {}

    def json(self) -> dict:
        return self._body


@pytest.fixture
def outside(monkeypatch):
    """Stands in for the outside server: every GET gets `answer` (or raises it), and what was asked is kept."""
    server = type("Outside", (), {"answer": _Answer(), "asked": []})()

    class FakeClient:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *error):
            return False

        async def get(self, url, headers=None):
            server.asked.append((url, headers))
            if isinstance(server.answer, Exception):
                raise server.answer
            return server.answer

    monkeypatch.setattr("api.test.httpx.AsyncClient", FakeClient)
    return server


def _tested(client, name: str, **body) -> tuple[int, dict]:
    answer = client.post(f"/api/test/{name}", json={"url": SERVER, **body})
    return answer.status_code, answer.json()


# name, the body's key field, what the server sends, the address asked, the answer
CONNECTIONS = [
    ("plex", "token", {"MediaContainer": {"friendlyName": "Den", "version": "1.41.0"}}, f"{SERVER}/",
     {"success": True, "message": "Connected to Plex: Den", "version": "1.41.0"}),
    ("jellyfin", "token", {"ServerName": "Attic", "Version": "10.10.3"}, f"{SERVER}/System/Info",
     {"success": True, "message": "Connected to Jellyfin: Attic", "version": "10.10.3"}),
    ("tofa", "token", {"version": "0.9.1"}, f"{SERVER}/api/v1/system/info",
     {"success": True, "message": "Connected to Tofa", "version": "0.9.1"}),
    ("sonarr", "api_key", {"version": "4.0.10"}, f"{SERVER}/api/v3/system/status",
     {"success": True, "message": "Connected to Sonarr v4.0.10", "version": "4.0.10"}),
    ("radarr", "api_key", {"version": "5.14.0"}, f"{SERVER}/api/v3/system/status",
     {"success": True, "message": "Connected to Radarr v5.14.0", "version": "5.14.0"}),
]

# What each test answers when the server's reply names neither itself nor its version
BARE_REPLIES = {
    "plex": {"success": True, "message": "Connected to Plex: Plex Server", "version": "Unknown"},
    "jellyfin": {"success": True, "message": "Connected to Jellyfin: Jellyfin Server", "version": "Unknown"},
    "tofa": {"success": True, "message": "Connected to Tofa", "version": "Unknown"},
    "sonarr": {"success": True, "message": "Connected to Sonarr vNone", "version": None},
    "radarr": {"success": True, "message": "Connected to Radarr vNone", "version": None},
}

# What each test says of a rejected key and of an address that is not there
REFUSALS = {
    "plex": ("Invalid Plex token - check your X-Plex-Token",
             "URL not found - ensure the Plex URL is correct (e.g. http://localhost:32400)"),
    "jellyfin": ("Invalid Jellyfin API key - create one under Dashboard → API Keys",
                 "URL not found - ensure the Jellyfin URL is correct (e.g. http://localhost:8096)"),
    "sonarr": ("Invalid API key - check Sonarr Settings → General → Security",
               "URL not found - if Sonarr has a Base URL configured, include it (e.g. http://localhost:8989/sonarr)"),
}


@pytest.mark.parametrize("name, key_field, sent, address, expected", CONNECTIONS)
def test_a_connection_test_answers_with_these_fields_and_no_others(client, outside, name, key_field, sent, address, expected):
    outside.answer = _Answer(body=sent)
    assert _tested(client, name, **{key_field: "the-key"}) == (200, expected)
    assert [asked_address for asked_address, _ in outside.asked] == [address]

    outside.answer = _Answer(body={})
    assert _tested(client, name, **{key_field: "the-key"}) == (200, BARE_REPLIES[name])


@pytest.mark.parametrize("name", sorted(REFUSALS))
def test_a_failed_connection_test_says_why(client, outside, name):
    key_field = "api_key" if name == "sonarr" else "token"
    bad_key, not_found = REFUSALS[name]

    outside.answer = _Answer(401)
    assert _tested(client, name, **{key_field: "wrong"}) == (400, {"detail": bad_key})
    outside.answer = _Answer(404)
    assert _tested(client, name, **{key_field: "k"}) == (400, {"detail": not_found})
    outside.answer = httpx.ConnectError("refused")
    status, answer = _tested(client, name, **{key_field: "k"})
    assert status == 503 and answer["detail"].startswith("Cannot connect to ")
    outside.answer = httpx.ReadTimeout("slow")
    assert _tested(client, name, **{key_field: "k"}) == (408, {"detail": "Connection timed out - check that the URL is reachable"})


def test_a_hidden_key_is_tested_as_the_saved_one(client, test_db, outside):
    hidden = "***masked***"
    assert _tested(client, "plex", token=hidden) == (
        400, {"detail": "API key is masked and no saved media server instance was found. Re-enter it."})

    upsert_setting(test_db, "plex_instances", json.dumps([{"name": "Den", "url": f"{SERVER}/", "api_key": "saved-key"}]))
    test_db.commit()
    outside.answer = _Answer(body={"MediaContainer": {"friendlyName": "Den", "version": "1.41.0"}})

    assert _tested(client, "plex", token=hidden)[0] == 200
    assert outside.asked[-1][1]["X-Plex-Token"] == "saved-key"


def _libraries(monkeypatch, server: str, connected: bool = True):
    """The server's own client, answering with two libraries the lists take and two they leave out."""

    class FakeServer:
        connect_status = connected

        def __init__(self, url, api_key):
            pass

        def get_libraries(self):
            return [
                MediaServerLibrary(key="1", title="Movies", type="movie"),
                MediaServerLibrary(key="b2", title="Shows", type="show"),
                MediaServerLibrary(key="3", title="Music", type="artist"),
                MediaServerLibrary(key="d4", title="Mixed", type=""),
            ]

    monkeypatch.setattr(f"util.media_server.{server}.{server.capitalize()}Client", FakeServer)


@pytest.mark.parametrize("server, first_key", [("plex", 1), ("jellyfin", "1"), ("tofa", "1")])
def test_a_library_list_answers_with_these_fields_and_no_others(client, monkeypatch, server, first_key):
    _libraries(monkeypatch, server)

    # A Plex key that is all digits is sent as a number; every other key is sent as text
    assert _tested(client, f"{server}/libraries", token="k") == (200, {
        "success": True,
        "libraries": [
            {"title": "Movies", "key": first_key, "type": "movie", "enabled": True},
            {"title": "Shows", "key": "b2", "type": "show", "enabled": True},
        ],
    })


@pytest.mark.parametrize("server, label", [("jellyfin", "Jellyfin"), ("tofa", "Tofa")])
def test_a_library_list_from_a_server_that_does_not_answer_says_so(client, monkeypatch, server, label):
    _libraries(monkeypatch, server, connected=False)

    assert _tested(client, f"{server}/libraries", token="k") == (
        500, {"detail": f"Error fetching libraries: Cannot connect to {label} - check the URL and API key"})
