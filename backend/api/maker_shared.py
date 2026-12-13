"""What the maker tools' route files share: a failed TMDB read told as an HTTP error, and the header that names a download."""
from typing import Any
from urllib.parse import quote

from fastapi import HTTPException

from services import maker_tmdb


def _tmdb_http_error(err: maker_tmdb.TmdbUpstreamError) -> HTTPException:
    """Convert a TmdbUpstreamError into the user-facing HTTPException for an endpoint (401 → bad-key 400)."""
    if err.status == 401:
        return HTTPException(status_code=400, detail="Invalid TMDB API key. Check it in Settings → General → API Keys.")
    told = f"{err.reason[:1].upper()}{err.reason[1:]}."
    # Asking again only helps when TMDB was out of reach, busy or down
    if err.status is None or err.status == 429 or err.status >= 500:
        told += " Try again shortly."
    elif err.status == 404:
        told += " It is not on TMDB."
    return HTTPException(status_code=502, detail=told)


def _tmdb_get_json(path: str, params: dict[str, Any], context: str, timeout: int = 10, cache_ttl: float = 0) -> dict[str, Any]:
    """Endpoint wrapper around maker_tmdb.fetch_json that surfaces failures as a user-facing HTTPException."""
    try:
        return maker_tmdb.fetch_json(path, params, context, timeout, cache_ttl=cache_ttl)
    except maker_tmdb.TmdbUpstreamError as err:
        raise _tmdb_http_error(err)


def _tmdb_raise_http(context: str, *, exc: Exception | None = None, status: int | None = None) -> HTTPException:
    """Log + build the user-facing HTTPException for a non-JSON TMDB call (image streams)."""
    reason = maker_tmdb.failure_reason(context, exc=exc, status=status)
    maker_tmdb.log_failure(reason, level=maker_tmdb.log_level(exc=exc, status=status), exc=exc)
    return _tmdb_http_error(maker_tmdb.TmdbUpstreamError(reason, status=status))


def _content_disposition(disposition_type: str, filename: str) -> str:
    """Content-Disposition value safe for non-latin-1 filenames (em dashes etc.).

    HTTP header values are latin-1; a raw non-latin-1 filename (em dash, etc.)
    crashes Starlette's header encoding (500), which is why Photopea hangs on load.
    RFC 6266 filename* carries those as UTF-8; latin-1-safe names keep the plain form.
    """
    try:
        filename.encode("latin-1")
    except UnicodeEncodeError:
        return f"{disposition_type}; filename*=utf-8''{quote(filename)}"
    return f'{disposition_type}; filename="{filename}"'
