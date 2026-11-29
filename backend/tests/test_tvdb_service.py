"""Tests for services/tvdb.py — the TheTVDB image source.

Covers the pure normalisation/grouping logic that turns TVDB's artwork records into the same
shape the TMDB gallery already renders. The HTTP layer is exercised through monkeypatched
transports rather than live calls.
"""
import pytest

import services.rejected_keys as rejected_keys
import services.tvdb as tvdb


@pytest.fixture(autouse=True)
def _reset_tvdb_caches():
    """Caches and the failure circuit are module-level, so reset them between tests."""
    tvdb._seasons_cache.clear()
    tvdb._token_cache.clear()
    tvdb._types_cache = None
    tvdb._consecutive_failures = 0
    tvdb._circuit_open_until = 0.0
    rejected_keys._logged_at.clear()
    yield
    tvdb._seasons_cache.clear()


# ---------------------------------------------------------------- categorisation

@pytest.mark.parametrize("slug, expected", [
    ("posters", "poster"),
    ("poster", "poster"),
    ("backgrounds", "background"),
    ("fanart", "background"),
    ("clearlogo", "logo"),
    ("Clear Logo", "logo"),
    ("logo", "logo"),
    # Types that exist on TVDB but don't map onto a poster/backdrop/logo role.
    ("banners", ""),
    ("icons", ""),
    ("clearart", ""),
    ("", ""),
])
def test_categorize_maps_only_the_three_roles(slug, expected):
    assert tvdb._categorize(slug, "") == expected


def test_categorize_falls_back_to_the_type_name():
    assert tvdb._categorize("", "Background") == "background"


# ---------------------------------------------------------------- language + urls

def test_normalize_language_converts_three_letter_codes():
    assert tvdb.normalize_language("eng") == "en"
    assert tvdb.normalize_language("spa") == "es"
    # Both the terminological and bibliographic spellings resolve.
    assert tvdb.normalize_language("deu") == "de"
    assert tvdb.normalize_language("ger") == "de"


def test_normalize_language_treats_blank_as_textless():
    assert tvdb.normalize_language(None) is None
    assert tvdb.normalize_language("") is None


def test_normalize_language_passes_through_unknown_codes():
    assert tvdb.normalize_language("zzz") == "zzz"


def test_absolute_image_url_leaves_absolute_refs_alone():
    url = "https://artworks.thetvdb.com/banners/posters/1-2.jpg"
    assert tvdb.absolute_image_url(url) == url


def test_absolute_image_url_expands_relative_refs():
    assert tvdb.absolute_image_url("banners/posters/1-2.jpg") == \
        "https://artworks.thetvdb.com/banners/posters/1-2.jpg"


@pytest.mark.parametrize("url, ok", [
    ("https://artworks.thetvdb.com/banners/x.jpg", True),
    ("https://cdn.thetvdb.com/x.jpg", True),                 # any artwork subdomain
    ("https://thetvdb.com/x.jpg", False),                    # the site itself serves no artwork
    ("http://artworks.thetvdb.com/banners/x.jpg", False),    # must be https
    ("https://evil.com/x.jpg", False),
    ("https://artworks.thetvdb.com.evil.com/x.jpg", False),  # suffix must be a real label
    ("", False),
])
def test_is_tvdb_image_url_allowlists_the_artwork_host(url, ok):
    assert tvdb.is_tvdb_image_url(url) is ok


# ---------------------------------------------------------------- grouping

# id -> (category, record_type), the shape artwork_types() returns. These are the real ids from
# a live /artwork/types call (Jul 2026) — the same type name has a different id per record type.
TYPES = {
    2: ("poster", "series"),
    3: ("background", "series"),
    23: ("logo", "series"),
    7: ("poster", "season"),
    8: ("background", "season"),
    14: ("poster", "movie"),
    15: ("background", "movie"),
    25: ("logo", "movie"),
    27: ("poster", "list"),
}


def _record(type_id, *, image="https://artworks.thetvdb.com/a.jpg", language="eng",
            includes_text=True, score=0, width=1000, height=1500):
    return {"type": type_id, "image": image, "language": language,
            "includesText": includes_text, "score": score, "width": width, "height": height}


def test_group_artwork_buckets_by_category():
    records = [_record(2), _record(3), _record(23)]
    out = tvdb.group_artwork(records, TYPES, "all")
    assert len(out["posters"]) == 1
    assert len(out["backdrops"]) == 1
    assert len(out["logos"]) == 1


def test_group_artwork_drops_unmapped_and_imageless_records():
    records = [_record(999), _record(2, image=""), _record(2)]
    out = tvdb.group_artwork(records, TYPES, "all")
    assert len(out["posters"]) == 1


def test_group_artwork_excludes_season_artwork_from_the_series_tabs():
    """/series/{id}/artworks really does return season artwork inline — a live Breaking Bad call
    came back with 154 season posters (type 7) alongside its 45 series posters (type 2), so
    without this filter the series poster tab shows every season's poster."""
    records = [_record(2)] + [_record(7) for _ in range(10)] + [_record(8)]
    out = tvdb.group_artwork(records, TYPES, "all")
    assert len(out["posters"]) == 1
    assert len(out["backdrops"]) == 0


def test_group_artwork_excludes_list_artwork():
    """TVDB's 'list' record has its own poster type (27), which isn't the title's artwork."""
    out = tvdb.group_artwork([_record(14), _record(27)], TYPES, "all")
    assert len(out["posters"]) == 1


def test_group_artwork_handles_movie_type_ids():
    """Movies use a different id per category than series do."""
    out = tvdb.group_artwork([_record(14), _record(15), _record(25)], TYPES, "all")
    assert (len(out["posters"]), len(out["backdrops"]), len(out["logos"])) == (1, 1, 1)


def test_group_artwork_keeps_season_artwork_when_title_only_is_off():
    out = tvdb.group_artwork([_record(7)], TYPES, "all", title_only=False)
    assert len(out["posters"]) == 1


def test_group_artwork_marks_includes_text_false_as_textless():
    out = tvdb.group_artwork([_record(2, language="eng", includes_text=False)], TYPES, "all")
    assert out["posters"][0]["language"] is None


def test_group_artwork_treats_missing_language_as_textless():
    out = tvdb.group_artwork([_record(2, language=None)], TYPES, "all")
    assert out["posters"][0]["language"] is None


def test_group_artwork_en_textless_filter_keeps_english_and_textless_only():
    records = [
        _record(2, language="eng"),
        _record(2, language="spa"),
        _record(2, language="eng", includes_text=False),
    ]
    out = tvdb.group_artwork(records, TYPES, "en+textless")
    assert [i["language"] for i in out["posters"]] == [None, "en"]  # textless sorts first


def test_group_artwork_specific_language_excludes_textless():
    records = [_record(2, language="spa"), _record(2, language=None)]
    out = tvdb.group_artwork(records, TYPES, "es")
    assert [i["language"] for i in out["posters"]] == ["es"]


def test_group_artwork_sorts_textless_first_then_by_score():
    records = [
        _record(2, language="eng", score=10),
        _record(2, language="eng", score=99),
        _record(2, language=None, score=1),
    ]
    out = tvdb.group_artwork(records, TYPES, "all")
    assert [i["vote_average"] for i in out["posters"]] == [1, 99, 10]


def test_group_artwork_emits_the_tmdb_gallery_shape():
    out = tvdb.group_artwork([_record(2, image="https://artworks.thetvdb.com/p.jpg")], TYPES, "all")
    entry = out["posters"][0]
    assert set(entry) == {"file_path", "width", "height", "language", "vote_average",
                          "url_thumb", "url_full"}
    # TVDB refs are absolute URLs, unlike TMDB's leading-slash file paths.
    assert entry["file_path"] == "https://artworks.thetvdb.com/p.jpg"
    assert entry["url_full"] == "https://artworks.thetvdb.com/p.jpg"


def test_group_artwork_falls_back_to_the_full_image_when_no_thumbnail():
    out = tvdb.group_artwork([_record(2)], TYPES, "all")
    assert out["posters"][0]["url_thumb"] == out["posters"][0]["url_full"]


# ---------------------------------------------------------------- season list

def _season(number, order="official", season_id=None, name="", image="", year=None):
    return {"id": season_id if season_id is not None else 100 + number,
            "number": number, "name": name, "image": image, "year": year,
            "type": {"type": order}}


def test_fetch_series_seasons_keeps_only_the_official_order(monkeypatch):
    """TVDB stacks several season orders in one array — a live Simpsons record carried 72 seasons
    (38 official + 33 dvd + 1 absolute). Without this filter the card would show all 72."""
    monkeypatch.setattr(tvdb, "_get", lambda *a, **k: {"seasons": [
        _season(0), _season(1), _season(2),
        _season(1, "dvd", season_id=901), _season(2, "dvd", season_id=902),
        _season(1, "absolute", season_id=903),
    ]})
    seasons = tvdb.fetch_series_seasons(tvdb_id=1, api_key="k", pin="")
    assert [s["number"] for s in seasons] == [0, 1, 2]
    assert [s["id"] for s in seasons] == [100, 101, 102]


def test_fetch_series_seasons_sorts_unordered_input(monkeypatch):
    monkeypatch.setattr(tvdb, "_get", lambda *a, **k: {"seasons": [
        _season(3), _season(1), _season(0), _season(2),
    ]})
    seasons = tvdb.fetch_series_seasons(tvdb_id=1, api_key="k", pin="")
    assert [s["number"] for s in seasons] == [0, 1, 2, 3]


def test_fetch_season_numbers_serves_the_cached_list_without_a_call(monkeypatch):
    tvdb._store_seasons(1, [{"id": 5, "number": 1}, {"id": 6, "number": 2}])
    monkeypatch.setattr(tvdb, "_get", lambda *a, **k: (_ for _ in ()).throw(AssertionError("no call expected")))
    assert tvdb.fetch_season_numbers(tvdb_id=1, api_key="k", pin="") == {5: 1, 6: 2}


def test_fetch_season_numbers_falls_back_to_the_light_outline(monkeypatch):
    """No cached list (or a cached failure) → the outline call, official order only."""
    tvdb._store_seasons(1, [], ttl=60)
    seen = {}
    monkeypatch.setattr(tvdb, "_get", lambda path, *a, **k: seen.update(path=path, params=k.get("params")) or {"seasons": [
        {"id": 5, "number": 1, "type": {"type": "official"}},
        {"id": 9, "number": 1, "type": {"type": "dvd"}},
        {"id": "junk", "number": 2, "type": {"type": "official"}},
    ]})
    assert tvdb.fetch_season_numbers(tvdb_id=1, api_key="k", pin="") == {5: 1}
    assert seen == {"path": "/series/1/extended", "params": {"short": "true"}}


def test_season_poster_numbers_maps_season_posters_through_the_official_ids():
    types = {2: ("poster", "series"), 7: ("poster", "season"), 8: ("background", "season")}
    art = {"image": "https://artworks.thetvdb.com/x.jpg"}
    records = [
        {"type": 2, "language": "eng", **art},
        {"type": 7, "language": "eng", "seasonId": 5, **art},
        {"type": 7, "language": "deu", "seasonId": 6, **art},
        {"type": 7, "language": "eng", "seasonId": 6, "image": ""},   # imageless
        {"type": 8, "language": None, "seasonId": 6, **art},          # background
        {"type": 7, "language": None, "seasonId": 99, **art},         # DVD-order id
        {"type": "junk"},
    ]
    assert tvdb.season_poster_numbers(records, types, "en+textless", {5: 1, 6: 2}) == [1]
    assert tvdb.season_poster_numbers(records, types, "all", {5: 1, 6: 2}) == [1, 2]
    assert tvdb.season_poster_numbers(records, types, "de", {5: 1, 6: 2}) == [2]


def test_fetch_series_seasons_keeps_seasons_with_no_order_type(monkeypatch):
    """An untyped season is kept rather than dropped — same fail-safe stance as record types."""
    monkeypatch.setattr(tvdb, "_get", lambda *a, **k: {"seasons": [{"id": 5, "number": 1}]})
    assert len(tvdb.fetch_series_seasons(tvdb_id=1, api_key="k", pin="")) == 1


def test_fetch_series_seasons_normalizes_fields(monkeypatch):
    monkeypatch.setattr(tvdb, "_get", lambda *a, **k: {"seasons": [
        _season(1, name="  Book One  ", image="banners/s1.jpg", year="2020"),
    ]})
    season = tvdb.fetch_series_seasons(tvdb_id=1, api_key="k", pin="")[0]
    assert season["name"] == "Book One"
    assert season["image"] == "https://artworks.thetvdb.com/banners/s1.jpg"
    assert season["year"] == "2020"


def test_fetch_series_seasons_skips_unparseable_rows(monkeypatch):
    monkeypatch.setattr(tvdb, "_get", lambda *a, **k: {"seasons": [
        _season(1), {"id": "x", "number": "y"}, "not-a-dict", {"number": 2},
    ]})
    assert [s["number"] for s in tvdb.fetch_series_seasons(tvdb_id=1, api_key="k", pin="")] == [1]


def test_fetch_series_seasons_handles_a_missing_series(monkeypatch):
    monkeypatch.setattr(tvdb, "_get", lambda *a, **k: None)   # 404 → _get returns None
    assert tvdb.fetch_series_seasons(tvdb_id=1, api_key="k", pin="") == []


def test_fetch_series_seasons_asks_for_the_episode_list_in_the_same_call(monkeypatch):
    calls = []

    def fake_get(path, *a, params=None, **k):
        calls.append((path, params))
        return {"seasons": []}

    monkeypatch.setattr(tvdb, "_get", fake_get)
    tvdb.fetch_series_seasons(tvdb_id=1, api_key="k", pin="")
    assert calls == [("/series/1/extended", {"short": "true", "meta": "episodes"})]


def test_fetch_series_seasons_counts_dated_episodes_per_season(monkeypatch):
    """A TBA episode is a real row with aired=null (live example: series 453694 S2), so the
    dated count is what tells an announced season from one that actually airs."""
    monkeypatch.setattr(tvdb, "_get", lambda *a, **k: {
        "seasons": [_season(0), _season(1), _season(2)],
        "episodes": [
            {"seasonNumber": 0, "aired": "2020-12-25"},
            {"seasonNumber": 1, "aired": "2020-02-01"},
            {"seasonNumber": 1, "aired": "2020-02-08"},
            {"seasonNumber": 2, "aired": None},
        ],
    })
    by_number = {s["number"]: s for s in tvdb.fetch_series_seasons(tvdb_id=1, api_key="k", pin="")}
    assert by_number[0]["episode_count"] == 1 and by_number[0]["dated_episode_count"] == 1
    assert by_number[1]["episode_count"] == 2 and by_number[1]["dated_episode_count"] == 2
    assert by_number[2]["episode_count"] == 1 and by_number[2]["dated_episode_count"] == 0


def test_fetch_series_seasons_counts_a_listed_but_episodeless_season_as_empty(monkeypatch):
    """An empty placeholder Specials contributes no episode rows at all — its zero count is
    what lets callers drop it, same as the old per-season lookup did."""
    monkeypatch.setattr(tvdb, "_get", lambda *a, **k: {
        "seasons": [_season(0), _season(1)],
        "episodes": [{"seasonNumber": 1, "aired": "2020-02-01"}],
    })
    by_number = {s["number"]: s for s in tvdb.fetch_series_seasons(tvdb_id=1, api_key="k", pin="")}
    assert by_number[0]["episode_count"] == 0 and by_number[0]["dated_episode_count"] == 0


def test_fetch_series_seasons_counts_are_none_without_an_episode_list(monkeypatch):
    """No episode list means "unknown", never "empty" — callers err towards keeping seasons."""
    monkeypatch.setattr(tvdb, "_get", lambda *a, **k: {"seasons": [_season(1)]})
    season = tvdb.fetch_series_seasons(tvdb_id=1, api_key="k", pin="")[0]
    assert season["episode_count"] is None
    assert season["dated_episode_count"] is None


def test_fetch_series_seasons_skips_malformed_episode_rows(monkeypatch):
    monkeypatch.setattr(tvdb, "_get", lambda *a, **k: {
        "seasons": [_season(1)],
        "episodes": ["not-a-dict", {"seasonNumber": "x"}, {"seasonNumber": 1, "aired": "2020-02-01"}],
    })
    season = tvdb.fetch_series_seasons(tvdb_id=1, api_key="k", pin="")[0]
    assert season["episode_count"] == 1
    assert season["dated_episode_count"] == 1


def test_fetch_season_artwork_resolves_the_number_through_the_season_list(monkeypatch):
    monkeypatch.setattr(tvdb, "fetch_series_seasons",
                        lambda **k: [{"id": 55, "number": 2, "name": "", "image": "", "year": None}])
    calls = []

    def fake_get(path, *a, **k):
        calls.append(path)
        return {"artwork": [{"type": 7}]}

    monkeypatch.setattr(tvdb, "_get", fake_get)
    out = tvdb.fetch_season_artwork(tvdb_id=1, season_number=2, api_key="k", pin="")
    assert calls == ["/seasons/55/extended"]
    assert len(out) == 1


def test_fetch_season_artwork_returns_empty_for_an_unknown_season(monkeypatch):
    monkeypatch.setattr(tvdb, "fetch_series_seasons", lambda **k: [{"id": 55, "number": 2}])
    assert tvdb.fetch_season_artwork(tvdb_id=1, season_number=9, api_key="k", pin="") == []


# ---------------------------------------------------------------- resilience
# A page of maker cards fires many season lookups at once. Each one holds an app thread while it
# waits, so an unhealthy TVDB used to spend the pool and stall unrelated work.

def test_bearer_logs_in_once_for_concurrent_callers(monkeypatch):
    """Without a login lock every concurrent cache-miss logs in — which is what produced the
    burst of identical 'login succeeded' lines."""
    import threading

    logins = []
    ready = threading.Barrier(8)

    def fake_login(api_key, pin):
        logins.append(1)
        return "tok"

    monkeypatch.setattr(tvdb, "_login", fake_login)

    def worker():
        ready.wait()
        tvdb._bearer("k", "")

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert len(logins) == 1


def test_login_warns_once_per_rejected_key(monkeypatch):
    class Resp:
        status_code = 401

    monkeypatch.setattr(tvdb.requests, "post", lambda *a, **k: Resp())
    warnings = []
    monkeypatch.setattr(rejected_keys, "log_warning", lambda tag, msg, **kw: warnings.append(msg))

    for _ in range(3):
        with pytest.raises(tvdb.TvdbError) as excinfo:
            tvdb._login("legacy-key", "")
        assert excinfo.value.status == 401

    assert len(warnings) == 1
    assert warnings[0].startswith("TheTVDB rejected the API key.")
    assert "Legacy v3 keys" in warnings[0]
    assert "Settings > General > API Keys" in warnings[0]

    # A different key or PIN is a new attempt and gets its own line.
    with pytest.raises(tvdb.TvdbError):
        tvdb._login("legacy-key", "1234")
    assert len(warnings) == 2
    assert warnings[1].startswith("TheTVDB rejected the API key and PIN.")


def test_login_warns_again_after_the_interval(monkeypatch):
    class Resp:
        status_code = 401

    monkeypatch.setattr(tvdb.requests, "post", lambda *a, **k: Resp())
    warnings = []
    monkeypatch.setattr(rejected_keys, "log_warning", lambda tag, msg, **kw: warnings.append(msg))

    with pytest.raises(tvdb.TvdbError):
        tvdb._login("k", "")
    rejected_keys._logged_at[("tvdb", "k")] -= rejected_keys.INTERVAL + 1
    with pytest.raises(tvdb.TvdbError):
        tvdb._login("k", "")
    assert len(warnings) == 2


def test_bearer_reuses_the_cached_token(monkeypatch):
    calls = []
    monkeypatch.setattr(tvdb, "_login", lambda k, p: (calls.append(1), "tok")[1])
    assert tvdb._bearer("k", "") == "tok"
    assert tvdb._bearer("k", "") == "tok"
    assert len(calls) == 1


def test_bearer_relogs_in_when_the_cached_token_is_the_stale_one(monkeypatch):
    tokens = iter(["old", "new"])
    monkeypatch.setattr(tvdb, "_login", lambda k, p: next(tokens))
    assert tvdb._bearer("k", "") == "old"
    # A 401 hands back the token that failed, so the cached copy must not satisfy the retry.
    assert tvdb._bearer("k", "", stale="old") == "new"


def test_series_seasons_are_cached_between_calls(monkeypatch):
    calls = []

    def fake_get(*a, **k):
        calls.append(1)
        return {"seasons": [_season(1)]}

    monkeypatch.setattr(tvdb, "_get", fake_get)
    tvdb.fetch_series_seasons(tvdb_id=7, api_key="k", pin="")
    tvdb.fetch_series_seasons(tvdb_id=7, api_key="k", pin="")
    assert len(calls) == 1


def test_a_failed_season_lookup_is_cached_so_it_isnt_retried_per_card(monkeypatch):
    calls = []

    def boom(*a, **k):
        calls.append(1)
        raise tvdb.TvdbError("HTTP 504")

    monkeypatch.setattr(tvdb, "_get", boom)
    with pytest.raises(tvdb.TvdbError):
        tvdb.fetch_series_seasons(tvdb_id=7, api_key="k", pin="")
    # The next card asking for the same series gets the cached empty result, not another call.
    assert tvdb.fetch_series_seasons(tvdb_id=7, api_key="k", pin="") == []
    assert len(calls) == 1


def test_repeated_failures_open_the_circuit(monkeypatch):
    monkeypatch.setattr(tvdb, "_bearer", lambda *a, **k: "tok")

    class Resp:
        status_code = 504

    monkeypatch.setattr(tvdb.requests, "get", lambda *a, **k: Resp())

    for _ in range(tvdb._FAIL_THRESHOLD):
        with pytest.raises(tvdb.TvdbError):
            tvdb._get("/series/1", "k", "")

    assert tvdb._circuit_is_open()
    # Now it fails fast without touching the network at all.
    monkeypatch.setattr(tvdb.requests, "get", lambda *a, **k: pytest.fail("circuit should be open"))
    with pytest.raises(tvdb.TvdbError):
        tvdb._get("/series/2", "k", "")


def test_a_success_resets_the_failure_run(monkeypatch):
    monkeypatch.setattr(tvdb, "_bearer", lambda *a, **k: "tok")

    class Bad:
        status_code = 502

    class Good:
        status_code = 200

        @staticmethod
        def json():
            return {"data": {"ok": True}}

    monkeypatch.setattr(tvdb.requests, "get", lambda *a, **k: Bad())
    for _ in range(tvdb._FAIL_THRESHOLD - 1):
        with pytest.raises(tvdb.TvdbError):
            tvdb._get("/series/1", "k", "")

    monkeypatch.setattr(tvdb.requests, "get", lambda *a, **k: Good())
    assert tvdb._get("/series/1", "k", "") == {"ok": True}
    assert tvdb._consecutive_failures == 0
    assert not tvdb._circuit_is_open()


# ---------------------------------------------------------------- id resolution

def test_resolve_tvdb_id_prefers_a_carried_id():
    assert tvdb.resolve_tvdb_id(media_type="tv", tvdb_id=1234, imdb_id="tt1",
                                api_key="k", pin="") == 1234


def test_resolve_tvdb_id_returns_none_for_tv_without_an_id():
    """TV never falls back to the IMDb search — TMDB already supplies its tvdb_id."""
    assert tvdb.resolve_tvdb_id(media_type="tv", tvdb_id=None, imdb_id="tt1",
                                api_key="k", pin="") is None


def test_resolve_tvdb_id_uses_the_remote_search_for_movies(monkeypatch):
    monkeypatch.setattr(tvdb, "resolve_movie_tvdb_id", lambda imdb, k, p: 555)
    assert tvdb.resolve_tvdb_id(media_type="movie", tvdb_id=0, imdb_id="tt1",
                                api_key="k", pin="") == 555


def test_resolve_movie_tvdb_id_picks_the_movie_entry(monkeypatch):
    monkeypatch.setattr(tvdb, "_get", lambda *a, **k: [
        {"series": {"id": 11}},
        {"movie": {"id": 22}},
    ])
    assert tvdb.resolve_movie_tvdb_id("tt123", "k", "") == 22


def test_resolve_movie_tvdb_id_returns_none_without_an_imdb_id():
    assert tvdb.resolve_movie_tvdb_id("", "k", "") is None


# ---------------------------------------------------------------------------
# fetch_series_outline / fetch_season_episodes (maker monitor premiere lookups)
# ---------------------------------------------------------------------------


def test_fetch_series_outline_keeps_official_seasons_and_air_dates(monkeypatch):
    import services.tvdb as tvdb_service
    payload = {
        "lastAired": "2026-09-27", "nextAired": "2026-09-27", "status": {"id": 1, "name": "Continuing"},
        "seasons": [
            {"number": 0, "type": {"type": "official"}},
            {"number": 2, "type": {"type": "official"}},
            {"number": 1, "type": {"type": "official"}},
            {"number": 1, "type": {"type": "dvd"}},
            {"number": 7, "type": {"type": "absolute"}},
            {"number": "x", "type": {"type": "official"}},
        ],
    }
    monkeypatch.setattr(tvdb_service, "_get", lambda *a, **k: payload)
    assert tvdb_service.fetch_series_outline(tvdb_id=1, api_key="k", pin="") == {
        "season_numbers": [0, 1, 2], "last_aired": "2026-09-27", "next_aired": "2026-09-27", "status": "Continuing",
    }


def test_fetch_series_outline_blank_dates_become_none(monkeypatch):
    import services.tvdb as tvdb_service
    monkeypatch.setattr(tvdb_service, "_get", lambda *a, **k: {"lastAired": "", "nextAired": "", "seasons": []})
    assert tvdb_service.fetch_series_outline(tvdb_id=1, api_key="k", pin="") == {
        "season_numbers": [], "last_aired": None, "next_aired": None, "status": None,
    }


def test_fetch_series_outline_returns_none_for_an_unknown_series(monkeypatch):
    import services.tvdb as tvdb_service
    monkeypatch.setattr(tvdb_service, "_get", lambda *a, **k: None)
    assert tvdb_service.fetch_series_outline(tvdb_id=1, api_key="k", pin="") is None


def test_fetch_season_episodes_asks_for_one_season_and_sorts(monkeypatch):
    import services.tvdb as tvdb_service
    seen = {}

    def fake_get(path, api_key, pin, params=None, *, what="data"):
        seen.update(path=path, params=params)
        return {"episodes": [
            {"number": 2, "seasonNumber": 38, "aired": "2026-10-04", "name": " Two ", "image": "/banners/episodes/2.jpg"},
            {"number": 1, "seasonNumber": 38, "aired": "2026-09-27", "name": "One",
             "image": "https://artworks.thetvdb.com/banners/episodes/1.jpg"},
            {"number": 3, "seasonNumber": 38, "aired": ""},
            {"number": None},
            "junk",
        ]}

    monkeypatch.setattr(tvdb_service, "_get", fake_get)
    rows = tvdb_service.fetch_season_episodes(tvdb_id=71663, season_number=38, api_key="k", pin="")
    assert seen == {"path": "/series/71663/episodes/official", "params": {"page": 0, "season": 38}}
    assert rows == [
        {"number": 1, "aired": "2026-09-27", "name": "One", "image": "https://artworks.thetvdb.com/banners/episodes/1.jpg"},
        {"number": 2, "aired": "2026-10-04", "name": "Two", "image": "https://artworks.thetvdb.com/banners/episodes/2.jpg"},
        {"number": 3, "aired": None, "name": "", "image": ""},
    ]


def test_fetch_season_episodes_is_empty_for_an_unknown_series(monkeypatch):
    import services.tvdb as tvdb_service
    monkeypatch.setattr(tvdb_service, "_get", lambda *a, **k: None)
    assert tvdb_service.fetch_season_episodes(tvdb_id=1, season_number=1, api_key="k", pin="") == []
