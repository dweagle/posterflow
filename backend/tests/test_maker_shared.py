"""What the maker tools' route files share, asked directly: the header that names a download, and what a failed TMDB read
tells the page."""
from api.maker_shared import _content_disposition, _tmdb_get_json, _tmdb_http_error, _tmdb_raise_http


def test_content_disposition_em_dash_is_latin1_safe():
    # Regression: a raw em dash in the header value crashed Starlette's latin-1
    # header encoding (500), so Photopea hung on load. Must stay latin-1 encodable.
    header = _content_disposition("inline", "Alien — Romulus (2024).psd")
    header.encode("latin-1")  # would raise UnicodeEncodeError before the fix
    assert header.startswith("inline; filename*=utf-8''")
    assert "%E2%80%94" in header


def test_content_disposition_ascii_name_uses_plain_filename():
    assert _content_disposition("attachment", "Movie.psd") == 'attachment; filename="Movie.psd"'


def test_content_disposition_keeps_an_accented_name_in_the_plain_form():
    assert _content_disposition("inline", "Amélie (2001).psd") == 'inline; filename="Amélie (2001).psd"'


def test_a_failed_tmdb_read_says_to_try_again_only_when_that_can_help():
    from services.maker_tmdb import TmdbUpstreamError

    cases = (
        ("TMDB timed out loading images", None, "TMDB timed out loading images. Try again shortly."),
        ("couldn't reach TMDB for images (network/DNS, or TMDB is down)", None, "Couldn't reach TMDB for images (network/DNS, or TMDB is down). Try again shortly."),
        ("TMDB sent an unreadable (non-JSON) response loading images", None, "TMDB sent an unreadable (non-JSON) response loading images. Try again shortly."),
        ("TMDB rate-limited loading images (HTTP 429)", 429, "TMDB rate-limited loading images (HTTP 429). Try again shortly."),
        ("TMDB temporarily unavailable loading images (HTTP 503)", 503, "TMDB temporarily unavailable loading images (HTTP 503). Try again shortly."),
        ("TMDB returned HTTP 520 loading images", 520, "TMDB returned HTTP 520 loading images. Try again shortly."),
        ("TMDB returned HTTP 404 loading images", 404, "TMDB returned HTTP 404 loading images. It is not on TMDB."),
        ("TMDB returned HTTP 403 loading images", 403, "TMDB returned HTTP 403 loading images."),
    )
    for reason, status, told in cases:
        error = _tmdb_http_error(TmdbUpstreamError(reason, status=status))
        assert (error.status_code, error.detail) == (502, told)


def test_a_rejected_tmdb_key_says_where_to_fix_it():
    from services.maker_tmdb import TmdbUpstreamError

    error = _tmdb_http_error(TmdbUpstreamError("TMDB rejected the API key (HTTP 401)", status=401))
    assert (error.status_code, error.detail) == (400, "Invalid TMDB API key. Check it in Settings → General → API Keys.")


def test_a_tmdb_read_passes_on_its_time_limit_and_how_long_to_keep_the_answer(monkeypatch):
    asked = []

    def read(path, params, context, timeout=10, cache_ttl=0):
        asked.append((path, params, context, timeout, cache_ttl))
        return {"id": 1}

    monkeypatch.setattr("services.maker_tmdb.fetch_json", read)
    assert _tmdb_get_json("/movie/1", {"api_key": "k"}, "details", 25, cache_ttl=300) == {"id": 1}
    assert _tmdb_get_json("/movie/2", {}, "overview") == {"id": 1}
    assert asked == [("/movie/1", {"api_key": "k"}, "details", 25, 300), ("/movie/2", {}, "overview", 10, 0)]


def test_a_failed_image_download_is_logged_and_says_what_went_wrong(monkeypatch):
    import requests

    logged = []
    monkeypatch.setattr("services.maker_tmdb.log_failure", lambda reason, *, level, exc=None: logged.append((reason, level.__name__, exc)))
    timed_out = requests.exceptions.Timeout()
    error = _tmdb_raise_http("image download", exc=timed_out)
    assert (error.status_code, error.detail) == (502, "TMDB timed out loading image download. Try again shortly.")
    assert logged == [("TMDB timed out loading image download", "log_error", timed_out)]
