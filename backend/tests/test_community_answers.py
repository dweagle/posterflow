"""What each community route answers with, whole. The community service is faked."""
import json
from types import SimpleNamespace

import httpx
import pytest

from api import community
from models.setting import get_setting_value

REQUEST_ID = "11111111-2222-3333-4444-555555555555"


class _Resp:
    def __init__(self, data=None, headers=None, status_code=200):
        self._data, self.headers, self.status_code = data, headers or {}, status_code
        self.text = json.dumps(data)

    def json(self):
        return self._data

    def raise_for_status(self):
        if self.status_code >= 400:
            raise httpx.HTTPStatusError("refused", request=None, response=self)


@pytest.fixture
def service(monkeypatch):
    """The community service: what the routes ask it, in order, and what it answers."""
    state = SimpleNamespace(asked=[], answer=lambda method, what, sent: _Resp([]))

    class Client:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def _ask(self, method, url, sent):
            what = url.removeprefix(community.SUPABASE_URL)
            state.asked.append((method, what, sent))
            return state.answer(method, what, sent)

        async def get(self, url, headers=None, params=None):
            return await self._ask("GET", url, params)

        async def post(self, url, headers=None, json=None):
            return await self._ask("POST", url, json)

    monkeypatch.setattr(community.httpx, "AsyncClient", Client)
    community._cache_clear()
    yield state
    community._cache_clear()


def test_keeping_the_discord_login_answers_with_these_fields_and_no_others(client, test_db, service):
    sent = {"discord_user_id": " 42 ", "discord_username": " maker ", "discord_token": " signed "}
    assert client.post("/api/community/identity", json=sent).json() == {"ok": True}
    assert json.loads(get_setting_value(test_db, community.SETTING_DISCORD_IDENTITY)) == {
        "discord_user_id": "42", "discord_username": "maker", "discord_token": "signed"}
    assert client.post("/api/community/identity", json={"discord_user_id": "  "}).status_code == 400
    assert service.asked == []


def test_the_open_request_count_answers_with_these_fields_and_no_others(client, service):
    service.answer = lambda method, what, sent: _Resp([{"id": REQUEST_ID}], headers={"content-range": "0-0/7"})
    assert client.get("/api/community/requests/count").json() == {"count": 7}
    assert service.asked == [("GET", "/rest/v1/poster_requests", {"select": "id", "status": "eq.pending", "limit": 1})]
    service.answer = lambda method, what, sent: _Resp({"message": "down"}, status_code=500)
    assert client.get("/api/community/requests/count").json() == {"count": 0}  # the badge shows nothing when the service is down


def test_my_request_counts_answer_with_these_fields_and_no_others(client, service):
    assert client.get("/api/community/requests/my-counts").json() == {"pending": 0, "in_progress": 0}
    assert service.asked == []  # nobody connected: nothing to ask
    service.answer = lambda method, what, sent: _Resp([{"status": "pending"}, {"status": "in_progress"}, {"status": "pending"}, {"status": "fulfilled"}])
    assert client.get("/api/community/requests/my-counts", params={"discord_id": " 42 "}).json() == {"pending": 2, "in_progress": 1}
    assert service.asked == [("GET", "/rest/v1/poster_requests", {"select": "status", "requested_by_discord_id": "eq.42", "status": "in.(pending,in_progress)"})]
    service.answer = lambda method, what, sent: _Resp(None, status_code=500)
    assert client.get("/api/community/requests/my-counts", params={"discord_id": "42"}).json() == {"pending": 0, "in_progress": 0}


def test_the_styles_a_title_was_made_in_answer_with_these_fields_and_no_others(client, service):
    service.answer = lambda method, what, sent: _Resp([{"style_tags": ["MM2K Style"]}, {"style_tags": None}, {"style_tags": ["CL2K"]}, {"style_tags": ["MM2K Style", "4K"]}])
    made = client.get("/api/community/requests/fulfilled-styles", params={"media_type": "season", "tmdb_id": 603, "season_number": 2})
    assert made.json() == {"styles": ["", "CL2K", "MM2K"]}
    assert service.asked == [("GET", "/rest/v1/poster_requests", {
        "select": "style_tags", "media_type": "eq.season", "status": "eq.fulfilled", "tmdb_id": "eq.603", "season_number": "eq.2"})]
    assert client.get("/api/community/requests/fulfilled-styles", params={"media_type": "movie"}).json() == {"styles": []}  # no id and no title
    service.answer = lambda method, what, sent: _Resp(None, status_code=500)
    assert client.get("/api/community/requests/fulfilled-styles", params={"media_type": "movie", "title": " Own Film "}).json() == {"styles": []}
    assert service.asked[-1] == ("GET", "/rest/v1/poster_requests", {
        "select": "style_tags", "media_type": "eq.movie", "status": "eq.fulfilled", "tmdb_id": "is.null", "title": "ilike.Own Film"})


def test_clearing_the_kept_reads_answers_with_these_fields_and_no_others(client, service):
    service.answer = lambda method, what, sent: _Resp([{"discord_id": "1", "name": "Ann", "count": 2}])
    first = client.get("/api/community/lists/owners").json()
    assert client.get("/api/community/lists/owners").json() == first == {"owners": [{"id": "1", "name": "Ann", "count": 2}]}
    assert len(service.asked) == 1  # the second read came from the kept answer
    assert client.post("/api/community/cache/clear").json() == {"ok": True}
    client.get("/api/community/lists/owners")
    assert len(service.asked) == 2


def test_sending_a_request_answers_with_these_fields_and_no_others(client, service):
    sent = {"tmdb_id": 603, "media_type": "movie", "title": " The Matrix ", "year": 1999, "style_tags": ["CL2K Style"], "discord_token": "signed"}
    results = iter([{"is_new": True, "request_id": REQUEST_ID}, {"upgraded": True, "request_id": REQUEST_ID}, {"is_new": False}])
    service.answer = lambda method, what, sent: _Resp(next(results) if method == "POST" else [])
    assert client.post("/api/community/requests", json=sent).json() == {"status": "created", "request_id": REQUEST_ID}
    assert client.post("/api/community/requests", json=sent).json() == {"status": "upgraded", "request_id": REQUEST_ID}
    assert client.post("/api/community/requests", json=sent).json() == {"status": "already_requested", "request_id": ""}
    assert service.asked[1] == ("POST", "/functions/v1/submit-request", {
        "token": "signed", "client": community.CLIENT_ID, "p_tmdb_id": 603, "p_media_type": "movie", "p_title": "The Matrix", "p_year": 1999,
        "p_season_number": None, "p_poster_path": None, "p_imdb_id": None, "p_tvdb_id": None, "p_notes": None, "p_style_tags": ["CL2K Style"],
        "p_requested_by": None, "p_ping_discord_id": None})
    # Refused before or by the service: the reason comes back as the error
    assert client.post("/api/community/requests", json={**sent, "discord_token": None}).status_code == 401
    service.answer = lambda method, what, sent: _Resp([{"id": REQUEST_ID, "style_tags": ["CL2K Style"]}])
    refused = client.post("/api/community/requests", json=sent)
    assert (refused.status_code, refused.json()) == (409, {"detail": "'The Matrix' already has an active CL2K request."})


def test_the_people_wanting_list_items_answer_with_these_fields_and_no_others(client, service):
    service.answer = lambda method, what, sent: _Resp([
        {"discord_id": "2", "name": "zed", "count": 3}, {"discord_id": "1", "name": None, "count": None}, {"discord_id": None, "name": "nobody", "count": 9}])
    owners = client.get("/api/community/lists/owners", params={"status": "all", "media_type": "show"})
    assert owners.json() == {"owners": [{"id": "1", "name": "1", "count": 0}, {"id": "2", "name": "zed", "count": 3}]}
    assert service.asked == [("POST", "/rest/v1/rpc/community_list_owners", {"p_statuses": ["open", "in_progress", "fulfilled"], "p_media_type": "show"})]
    service.answer = lambda method, what, sent: _Resp({"message": "down"}, status_code=500)
    down = client.get("/api/community/lists/owners", params={"status": "fulfilled"})
    assert (down.status_code, down.json()) == (502, {"detail": "Failed to fetch list owners"})


def test_requests_and_list_items_pass_on_the_community_services_own_rows(client, service):
    request = {"id": REQUEST_ID, "title": "The Matrix", "status": "pending", "a_column_added_later": 1}
    item = {"id": REQUEST_ID, "title": "Dune", "status": "open", "poster_list_wanters": [{"discord_id": "1", "name": "Ann"}], "mine": [{"discord_id": "1"}]}

    def answer(method, what, sent):
        if what == "/rest/v1/poster_list_items":
            return _Resp([dict(item)], headers={"content-range": "0-0/31"})
        if what == "/rest/v1/rpc/search_community_list_items":
            return _Resp({"items": [dict(item)], "total": 1})
        if what == "/functions/v1/submit-list-items":
            return _Resp({"inserted": 1, "skipped": 0})
        return _Resp([dict(request)])

    service.answer = answer
    assert client.get("/api/community/requests", params={"status": "all"}).json() == {"requests": [request]}
    assert client.get("/api/community/claim-index").json() == {"requests": [request], "list_items": [item]}
    shown = {key: value for key, value in item.items() if key != "mine"}
    assert client.get("/api/community/lists", params={"added_by_discord_id": "1"}).json() == {"items": [shown], "total": 31}
    assert client.get("/api/community/lists", params={"search": "dune"}).json() == {"items": [item], "total": 1}
    published = client.post("/api/community/lists", json={"items": [{"media_type": "movie", "title": "Dune"}], "discord_token": "signed"})
    assert published.json() == {"inserted": 1, "skipped": 0}
