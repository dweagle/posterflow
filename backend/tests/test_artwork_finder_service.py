"""Tests for services/artwork_finder.py (the Artwork Finder feature)."""
import io
import json

from PIL import Image

import services.artwork_finder as af
from models.setting import upsert_setting


def _png_bytes(color=(200, 0, 0, 255), size=(20, 20)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGBA", size, color).save(buf, "PNG")
    return buf.getvalue()


def _jpg_bytes(color=(10, 20, 30), size=(1920, 1080)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, "JPEG")
    return buf.getvalue()


# ---------------------------------------------------------------- white logo


def test_is_white_logo_classifies_white_red_black():
    white = Image.new("RGBA", (10, 10), (255, 255, 255, 255))
    red = Image.new("RGBA", (10, 10), (200, 0, 0, 255))
    black = Image.new("RGBA", (10, 10), (0, 0, 0, 255))
    assert af.is_white_logo(white, 2.0)[0] is True
    assert af.is_white_logo(red, 2.0)[0] is False       # colored
    assert af.is_white_logo(black, 2.0)[0] is False      # dark counts as off-white


def test_make_logo_white_forces_white_keeps_alpha():
    im = Image.new("RGBA", (8, 8), (10, 120, 200, 128))
    out = af.make_logo_white(im).convert("RGBA")
    r, g, b, a = out.getpixel((4, 4))
    assert (r, g, b) == (255, 255, 255)
    assert a == 128                                        # alpha preserved
    # a fully-transparent pixel stays transparent
    im2 = Image.new("RGBA", (8, 8), (10, 120, 200, 0))
    assert af.make_logo_white(im2).convert("RGBA").getpixel((0, 0))[3] == 0


# ---------------------------------------------------------------- pickers


def _backdrops() -> dict:
    return {"backdrops": [
        {"file_path": "/c.jpg", "iso_639_1": None, "width": 1920, "vote_average": 5},
        {"file_path": "/d.jpg", "iso_639_1": None, "width": 3840, "vote_average": 8},
        {"file_path": "/e.jpg", "iso_639_1": "en", "width": 3840, "vote_average": 10},
        {"file_path": "/f.jpg", "iso_639_1": None, "width": 1280, "vote_average": 9},
    ]}


def test_backdrop_candidates_strict_drops_text_and_narrow():
    # Auto-pick's rule: textless only, at least min_width wide, best first.
    out = af.backdrop_candidates(_backdrops(), 1920)
    assert [b["file_path"] for b in out] == ["/d.jpg", "/c.jpg"]


def test_backdrop_candidates_browse_lists_everything_textless_first():
    # The interactive browser keeps the narrow (/f) and text-tagged (/e) ones — obscure titles
    # often have nothing else — but ranks textless ahead of them.
    out = af.backdrop_candidates(_backdrops(), 1920, textless_only=False)
    assert [b["file_path"] for b in out] == ["/f.jpg", "/d.jpg", "/c.jpg", "/e.jpg"]


def test_logo_candidates_png_only_sorted():
    images = {"logos": [
        {"file_path": "/a.svg", "vote_average": 10, "width": 800},
        {"file_path": "/b.png", "vote_average": 3, "width": 800},
        {"file_path": "/c.png", "vote_average": 7, "width": 800},
    ]}
    out = af.logo_candidates(images)
    assert [l["file_path"] for l in out] == ["/c.png", "/b.png"]


# ---------------------------------------------------------------- canonical filename (IDarr writer)


def test_build_filename_uses_idarr_convention():
    movie = af.FinderItem(title="Back to the Future", year=1985, tmdb_id=105,
                          imdb_id="tt0088763", media_type="movie")
    assert af.build_filename(movie, "logo") == "Back to the Future (1985) {tmdb-105} {imdb-tt0088763} - logo.png"

    tv = af.FinderItem(title="The Office", year=2005, tmdb_id=2316, tvdb_id=73244,
                       imdb_id="tt0386676", media_type="tv")
    # tvdb only appears for tv, order tmdb/tvdb/imdb, square -> .jpg
    assert af.build_filename(tv, "squareart") == "The Office (2005) {tmdb-2316} {tvdb-73244} {imdb-tt0386676} - squareart.jpg"
    # a movie never carries a tvdb tag even if one is set
    movie2 = af.FinderItem(title="X", year=2000, tmdb_id=1, tvdb_id=999, media_type="movie")
    assert "{tvdb-" not in af.build_filename(movie2, "background")


def test_build_download_filename_by_role():
    movie = af.FinderItem(title="Dune", year=2021, tmdb_id=438631, imdb_id="tt1160419", media_type="movie")
    assert af.build_download_filename(movie, "poster", None, ".jpg") == "Dune (2021) {tmdb-438631} {imdb-tt1160419}.jpg"
    assert af.build_download_filename(movie, "background", None, ".jpg") == "Dune (2021) {tmdb-438631} {imdb-tt1160419} - background.jpg"
    assert af.build_download_filename(movie, "logo", None, ".png") == "Dune (2021) {tmdb-438631} {imdb-tt1160419} - logo.png"
    tv = af.FinderItem(title="The Office", year=2005, tmdb_id=2316, tvdb_id=73244, media_type="tv")
    assert af.build_download_filename(tv, "poster", 3, ".jpg") == "The Office (2005) {tmdb-2316} {tvdb-73244} - Season 3.jpg"
    assert af.build_download_filename(tv, "poster", 0, ".jpg") == "The Office (2005) {tmdb-2316} {tvdb-73244} - Specials.jpg"


# ---------------------------------------------------------------- save into a scope


def test_save_candidate_writes_convention_name_into_subfolder(tmp_path, monkeypatch):
    monkeypatch.setattr(af, "_download_bytes", lambda *a, **k: _jpg_bytes())
    item = af.FinderItem(title="Dune", year=2021, tmdb_id=438631, media_type="movie")
    res = af.save_candidate(source_dir=tmp_path, is_asset_drive=True, item=item,
                            subtype="background", source="tmdb", ref="/x.jpg", session=None)
    assert res["written"] == "Dune (2021) {tmdb-438631} - background.jpg"
    assert res["subfolder"] == "backgrounds"
    assert (tmp_path / "backgrounds" / res["written"]).is_file()


def test_save_candidate_make_white_recolors_logo(tmp_path, monkeypatch):
    monkeypatch.setattr(af, "_download_bytes", lambda *a, **k: _png_bytes((200, 0, 0, 255)))
    item = af.FinderItem(title="Foo", year=2020, tmdb_id=7, media_type="movie")
    res = af.save_candidate(source_dir=tmp_path, is_asset_drive=True, item=item, subtype="logo",
                            source="tmdb", ref="/l.png", session=None, make_white=True)
    saved = tmp_path / "logos" / res["written"]
    assert saved.is_file()
    with Image.open(saved) as im:
        assert im.convert("RGBA").getpixel((10, 10))[:3] == (255, 255, 255)


def test_save_candidate_exists_then_overwrite(tmp_path, monkeypatch):
    monkeypatch.setattr(af, "_download_bytes", lambda *a, **k: _jpg_bytes())
    item = af.FinderItem(title="Dune", year=2021, tmdb_id=438631, media_type="movie")
    kw = dict(source_dir=tmp_path, is_asset_drive=True, item=item, subtype="background",
              source="tmdb", ref="/x.jpg", session=None)
    first = af.save_candidate(**kw)
    assert first["status"] == "added" and first["archived"] is False
    # a second add without confirmation reports the collision and leaves the file untouched
    second = af.save_candidate(**kw)
    assert second["status"] == "exists" and second["archived"] is False
    assert (tmp_path / "backgrounds" / first["written"]).is_file()
    # confirming overwrites (archiving the previous copy to duplicates)
    third = af.save_candidate(**kw, confirm_overwrite=True)
    assert third["status"] == "added" and third["archived"] is True


def test_save_candidate_crop_makes_square(tmp_path, monkeypatch):
    # a 400x200 source cropped to a 150x150 square becomes the item's square art
    def _wide(*a, **k):
        buf = io.BytesIO()
        Image.new("RGB", (400, 200), (10, 20, 30)).save(buf, "JPEG")
        return buf.getvalue()

    monkeypatch.setattr(af, "_download_bytes", _wide)
    item = af.FinderItem(title="Dune", year=2021, tmdb_id=438631, media_type="movie")
    res = af.save_candidate(source_dir=tmp_path, is_asset_drive=True, item=item, subtype="squareart",
                            source="tmdb", ref="/p.jpg", session=None, crop=(50, 25, 150, 150))
    assert res["status"] == "added"
    assert res["written"] == "Dune (2021) {tmdb-438631} - squareart.jpg"
    with Image.open(tmp_path / "squareart" / res["written"]) as im:
        assert im.size == (150, 150)


# ---------------------------------------------------------------- Plex token + provider


def test_get_plex_token_reads_first_instance(test_db):
    assert af.get_plex_token(test_db) is None
    upsert_setting(test_db, "plex_instances", json.dumps([{"name": "P", "url": "http://x", "api_key": "TOKEN123"}]))
    test_db.commit()
    assert af.get_plex_token(test_db) == "TOKEN123"


def test_list_candidates_logos_tmdb_only_square_from_plex(monkeypatch):
    # Logos/backgrounds are TMDB only; Plex is used ONLY for square art (its logo/backdrop are
    # not offered). Square art has no dims from Plex, so they're probed.
    monkeypatch.setattr(af, "tmdb_images", lambda *a, **k: {
        "logos": [{"file_path": "/l.png", "width": 800, "height": 310, "vote_average": 9}]})
    monkeypatch.setattr(af, "_download_bytes", lambda *a, **k: _png_bytes((255, 255, 255, 255), size=(800, 310)))
    monkeypatch.setattr(af, "_probe_size", lambda *a, **k: (1400, 1400))

    class FakePlex:
        def images(self, item):
            return {"clearLogo": "https://provider-static.plex.tv/l.png",
                    "background": "https://provider-static.plex.tv/bg.jpg",
                    "backgroundSquare": "https://provider-static.plex.tv/sq.jpg"}

    item = af.FinderItem(title="X", year=2020, tmdb_id=1, media_type="movie")
    out = af.list_candidates(item, ["logo", "background", "squareart"], tmdb_api_key="k",
                             plex=FakePlex(), session=None, evaluate_white=True)
    # logos: TMDB only, no Plex clearLogo
    assert len(out["logos"]) == 1 and out["logos"][0]["source"] == "tmdb"
    assert out["logos"][0]["is_white"] is True
    # backgrounds: never Gracenote (Plex background dropped)
    assert not any(c["source"] == "gracenote" for c in out["backgrounds"])
    # square art: Plex only, dims probed
    assert len(out["squareart"]) == 1 and out["squareart"][0]["source"] == "gracenote"
    assert out["squareart"][0]["width"] == 1400


def test_plex_provider_parses_images(monkeypatch):
    import requests
    provider = af.PlexMetadataProvider("tok", requests.Session())

    def fake_get(path, **params):
        if path == "/library/metadata/matches":
            return {"MediaContainer": {"Metadata": [{"guid": "plex://movie/RK123"}]}}
        if path == "/library/metadata/RK123":
            return {"MediaContainer": {"Metadata": [{"Image": [
                {"type": "backgroundSquare", "url": "https://provider-static.plex.tv/sq.jpg"},
                {"type": "clearLogo", "url": "https://provider-static.plex.tv/logo.png"},
            ]}]}}
        return None

    monkeypatch.setattr(provider, "_get", fake_get)
    item = af.FinderItem(title="X", year=2020, tmdb_id=1, media_type="movie")
    assert provider.rating_key(item) == "RK123"
    imgs = provider.images(item)
    assert imgs["backgroundSquare"].endswith("sq.jpg")
    assert imgs["clearLogo"].endswith("logo.png")


# ---------------------------------------------------------------- fanart.tv source

def _fanart_movie_record():
    return {
        "hdmovielogo": [{"url": "https://assets.fanart.tv/fanart/movies/1/hdmovielogo/l.png", "lang": "en", "likes": "2"}],
        "moviebackground": [
            {"url": "https://assets.fanart.tv/fanart/movies/1/moviebackground/bg.jpg", "lang": "00", "likes": "1"},
            {"url": "https://assets.fanart.tv/fanart/movies/1/moviebackground/text.jpg", "lang": "en", "likes": "5"},
        ],
        "movieposter": [{"url": "https://assets.fanart.tv/fanart/movies/1/movieposter/p.jpg", "lang": "en", "likes": "1"}],
    }


def _never(*a, **k):
    raise AssertionError("must not be consulted under the fanart.tv tab")


class _NeverPlex:
    def images(self, item):
        _never()


def test_list_candidates_fanart_source_skips_tmdb_and_plex(monkeypatch):
    monkeypatch.setattr(af.fanart_service, "fetch_artwork", lambda **k: _fanart_movie_record())
    monkeypatch.setattr(af, "tmdb_images", _never)

    item = af.FinderItem(title="X", year=2020, tmdb_id=1, media_type="movie")
    out = af.list_candidates(item, ["logo", "background", "squareart", "poster"], tmdb_api_key="",
                             plex=_NeverPlex(), session=None, source="fanart", fanart_api_key="k",
                             textless_backgrounds=False)
    assert [c["source"] for c in out["logos"]] == ["fanart"]
    assert (out["logos"][0]["width"], out["logos"][0]["height"]) == (800, 310)
    assert [c["language"] for c in out["backgrounds"]] == [None, "en"]   # textless first
    assert out["squareart"] == []
    assert out["posters"][0]["ref"].endswith("/p.jpg")


def test_list_candidates_fanart_strict_backgrounds_keep_textless_only(monkeypatch):
    monkeypatch.setattr(af.fanart_service, "fetch_artwork", lambda **k: _fanart_movie_record())
    item = af.FinderItem(title="X", year=2020, tmdb_id=1, media_type="movie")
    out = af.list_candidates(item, ["background"], tmdb_api_key="", plex=None, session=None,
                             source="fanart", fanart_api_key="k")
    assert [c["ref"].rsplit("/", 1)[1] for c in out["backgrounds"]] == ["bg.jpg"]


def test_fanart_candidate_groups_are_empty_for_collections(monkeypatch):
    monkeypatch.setattr(af.fanart_service, "fetch_artwork", _never)
    item = af.FinderItem(title="X Collection", year=None, tmdb_id=10, media_type="collection")
    assert af.fanart_candidate_groups(item, "k", 1920) == {"logos": [], "backgrounds": [], "posters": [], "squareart": []}


def test_list_candidates_fanart_lists_only_textless_square_art(monkeypatch):
    record = _fanart_movie_record()
    record["moviesquare"] = [
        {"url": "https://assets.fanart.tv/fanart/movies/1/moviesquare/titled.jpg", "lang": "en", "likes": "9"},
        {"url": "https://assets.fanart.tv/fanart/movies/1/moviesquare/clean.jpg", "lang": "00", "likes": "1"},
    ]
    monkeypatch.setattr(af.fanart_service, "fetch_artwork", lambda **k: record)
    monkeypatch.setattr(af, "_probe_size", _never)
    item = af.FinderItem(title="X", year=2020, tmdb_id=1, media_type="movie")
    out = af.list_candidates(item, ["squareart"], tmdb_api_key="", plex=_NeverPlex(), session=None,
                             source="fanart", fanart_api_key="k")
    assert [c["ref"].rsplit("/", 1)[1] for c in out["squareart"]] == ["clean.jpg"]
    assert out["squareart"][0]["language"] is None
    assert (out["squareart"][0]["width"], out["squareart"][0]["height"]) == (1000, 1000)


# ---------------------------------------------------------------- Apple TV source

_APPLE_TMPL = "https://is1-ssl.mzstatic.com/image/thumb/abc/pr_source.jpg/{w}x{h}.{f}"


def _apple_show_listing():
    return {"id": "umc.cmc.1", "type": "Show", "title": "DECA-DENCE", "images": {
        "coverArt": {"url": _APPLE_TMPL, "width": 3000, "height": 3000},
        "coverArt16X9": {"url": _APPLE_TMPL, "width": 1920, "height": 1080},
        "previewFrame": {"url": _APPLE_TMPL, "width": 3840, "height": 2160},
        "fullColorContentLogo": {"url": _APPLE_TMPL, "width": 4315, "height": 878},
    }}


class _NoPlex:
    def images(self, item):
        raise AssertionError("must not be consulted under the Apple TV tab")


def test_list_candidates_apple_source_searches_by_title_and_skips_tmdb_and_plex(monkeypatch):
    seen = {}

    def fake_hints(tmdb_id, media_type, key):
        seen.update(tmdb_id=tmdb_id, key=key)
        return ["JP"], ["AU", "GB"]

    def fake_fetch(**kwargs):
        seen.update(kwargs)
        return af.apple_service.Found(item=_apple_show_listing(), iso="GB", storefront="143444")

    monkeypatch.setattr(af.apple_service, "storefront_hints", fake_hints)
    monkeypatch.setattr(af.apple_service, "fetch_artwork", fake_fetch)
    monkeypatch.setattr(af, "tmdb_images", lambda *a, **k: (_ for _ in ()).throw(AssertionError("no TMDB")))

    item = af.FinderItem(title="Deca-Dence", year=2020, tmdb_id=92588, media_type="tv")
    out = af.list_candidates(item, ["logo", "background", "squareart", "poster"], tmdb_api_key="k",
                             plex=_NoPlex(), session=None, source="apple", textless_backgrounds=False)
    assert seen["tmdb_id"] == 92588 and seen["key"] == "k"
    assert seen["title"] == "Deca-Dence" and seen["year"] == 2020
    assert [iso for iso, _ in seen["plan"].search_order] == ["GB", "AU", "US"]
    assert [c["source"] for c in out["logos"]] == ["apple"]
    assert out["logos"][0]["ref"].endswith("/4315x878.png")
    # A show's square cover art is offered as square art, title and all.
    assert [(c["width"], c["language"]) for c in out["squareart"]] == [(3000, "en")]
    assert out["posters"] == []
    assert sorted(b["width"] for b in out["backgrounds"]) == [1920, 3840]


def test_list_candidates_apple_strict_backgrounds_keep_textless_only(monkeypatch):
    monkeypatch.setattr(af.apple_service, "storefront_hints", lambda *a: ([], []))
    monkeypatch.setattr(af.apple_service, "fetch_artwork",
                        lambda **k: af.apple_service.Found(item=_apple_show_listing(), iso="US", storefront="143441"))
    item = af.FinderItem(title="Deca-Dence", year=2020, tmdb_id=None, media_type="tv")
    out = af.list_candidates(item, ["background"], tmdb_api_key="", plex=None, session=None,
                             source="apple", textless_backgrounds=True)
    assert [b["width"] for b in out["backgrounds"]] == [3840]


def test_list_candidates_apple_is_empty_when_no_store_lists_the_title(monkeypatch):
    monkeypatch.setattr(af.apple_service, "storefront_hints", lambda *a: ([], []))
    monkeypatch.setattr(af.apple_service, "fetch_artwork", lambda **k: None)
    item = af.FinderItem(title="BNA", year=2020, tmdb_id=None, media_type="tv")
    out = af.list_candidates(item, ["logo", "squareart"], tmdb_api_key="", plex=None, session=None, source="apple")
    assert out["logos"] == [] and out["squareart"] == []


# ---------------------------------------------------------------- the finder's own TMDB read


class _TmdbResp:
    def __init__(self, status=200, body=None, headers=None):
        self.status_code, self._body, self.headers = status, body, headers or {}
        self.ok = status < 400

    def raise_for_status(self):
        if self.status_code >= 400:
            raise af.requests.HTTPError(f"{self.status_code} Error", response=self)

    def json(self):
        if self._body is None:
            raise ValueError("not json")
        return self._body


def _tmdb_answers(monkeypatch, *answers):
    """TMDB gives these answers in turn. Returns the calls made, the pauses taken and the rejected keys noted."""
    left, calls, pauses, rejected = list(answers), [], [], []

    def fake_get(url, params=None, timeout=None):
        calls.append((url, dict(params or {}), timeout))
        answer = left.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(af.requests, "get", fake_get)
    monkeypatch.setattr("core.rate_limiter.tmdb_bucket.acquire", lambda: None)  # its own waits are not the pauses looked at here
    monkeypatch.setattr(af.time, "sleep", pauses.append)
    monkeypatch.setattr("services.rejected_keys.warn_rejected_key", lambda source, key, **kwargs: rejected.append((source, key)))
    return calls, pauses, rejected


def test_tmdb_get_sends_the_key_and_reads_the_answer(monkeypatch):
    calls, pauses, rejected = _tmdb_answers(monkeypatch, _TmdbResp(body={"id": 603}))
    assert af._tmdb_get("/movie/603/images", "key", include_image_language="en,null") == {"id": 603}
    assert calls == [("https://api.themoviedb.org/3/movie/603/images", {"include_image_language": "en,null", "api_key": "key"}, 15)]
    assert pauses == [] and rejected == []


def test_tmdb_get_gives_nothing_for_a_title_tmdb_does_not_have(monkeypatch):
    calls, pauses, rejected = _tmdb_answers(monkeypatch, _TmdbResp(404))
    assert af._tmdb_get("/movie/1", "key") is None
    assert len(calls) == 1 and pauses == [] and rejected == []


def test_tmdb_get_waits_and_asks_again_when_told_to_slow_down_or_cut_off(monkeypatch):
    calls, pauses, rejected = _tmdb_answers(
        monkeypatch, _TmdbResp(429, headers={"Retry-After": "3"}), af.requests.ConnectionError("down"), _TmdbResp(body={"id": 2}))
    assert af._tmdb_get("/tv/2", "key") == {"id": 2}
    assert len(calls) == 3 and pauses == [3.0, 1.0]


def test_tmdb_get_notes_a_rejected_key_each_time_it_is_refused(monkeypatch):
    calls, pauses, rejected = _tmdb_answers(monkeypatch, _TmdbResp(401), _TmdbResp(401), _TmdbResp(401))
    assert af._tmdb_get("/tv/2", "bad-key") is None
    assert len(calls) == 3 and pauses == [0.5, 1.0] and rejected == [("tmdb", "bad-key")] * 3


def test_tmdb_get_does_not_wait_after_its_last_try(monkeypatch):
    down, busy = af.requests.ConnectionError("down"), _TmdbResp(429, headers={"Retry-After": "3"})
    for failure, waits in ((down, [0.5, 1.0]), (busy, [3.0, 3.0]), (_TmdbResp(503), [0.5, 1.0])):
        calls, pauses, rejected = _tmdb_answers(monkeypatch, failure, failure, failure)
        assert af._tmdb_get("/tv/2", "key") is None
        assert len(calls) == 3 and pauses == waits


def test_tmdb_get_waits_as_long_as_a_busy_tmdb_asks_between_one_and_ten_seconds(monkeypatch):
    def busy(asked=None):
        return _TmdbResp(429, headers={} if asked is None else {"Retry-After": asked})

    calls, pauses, rejected = _tmdb_answers(monkeypatch, busy(), busy("60"), _TmdbResp(body={"id": 2}))
    assert af._tmdb_get("/tv/2", "key") == {"id": 2} and pauses == [2.0, 10.0]
    calls, pauses, rejected = _tmdb_answers(monkeypatch, busy("0"), busy("soon"), _TmdbResp(body={"id": 2}))
    assert af._tmdb_get("/tv/2", "key") == {"id": 2} and pauses == [1.0, 2.0]


def test_tmdb_get_asks_again_after_any_failed_send_and_any_error_status_but_a_404(monkeypatch):
    failures = (af.requests.exceptions.ReadTimeout("timed out"), af.requests.exceptions.ChunkedEncodingError("cut off"), af.requests.ConnectionError("down"),
                _TmdbResp(400), _TmdbResp(403), _TmdbResp(500), _TmdbResp(503))
    for failure in failures:
        calls, pauses, rejected = _tmdb_answers(monkeypatch, failure, failure, _TmdbResp(body={"id": 2}))
        assert af._tmdb_get("/tv/2", "key") == {"id": 2}
        assert len(calls) == 3 and pauses == [0.5, 1.0]


def test_tmdb_get_gives_nothing_for_an_answer_it_cannot_read_and_hands_on_one_that_is_not_an_object(monkeypatch):
    calls, pauses, rejected = _tmdb_answers(monkeypatch, _TmdbResp(body=None), _TmdbResp(body={"id": 2}))
    assert af._tmdb_get("/tv/2", "key") is None and len(calls) == 1 and pauses == []
    calls, pauses, rejected = _tmdb_answers(monkeypatch, _TmdbResp(body=["en", "fr"]))
    assert af._tmdb_get("/configuration/languages", "key") == ["en", "fr"]


def test_a_tmdb_candidate_downloads_from_its_image_address():
    assert af._resolve_url("tmdb", "/abc.png") == "https://image.tmdb.org/t/p/original/abc.png"
    assert af._resolve_url("tvdb", "https://artworks.thetvdb.com/x.png") == "https://artworks.thetvdb.com/x.png"
