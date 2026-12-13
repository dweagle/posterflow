"""How the maker tools read TMDB: a failure named in plain words, and a short-lived cache for the reads a page repeats."""
import threading
import time
from typing import Any

import requests

from core.logging import LogTags, log_error, log_warning
from services import tmdb
from util.media_types import TMDB_LIBRARY_TYPES


class TmdbUpstreamError(Exception):
    """A TMDB call failed (timeout / unreachable / non-200 / bad JSON). `.reason` is human-readable; `.status` is the HTTP code, if any."""

    def __init__(self, reason: str, status: int | None = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.status = status


# Shared TMDB error layer: name the real cause (timeout/unreachable/5xx/429) in both the log and the toast.
# `context` is a short human label (e.g. "images", "TV details") spliced into the message.
def failure_reason(context: str, *, exc: Exception | None = None, status: int | None = None) -> str:
    """Short, specific cause for a failed TMDB call — shared by the toast endpoints and the background scans."""
    if exc is not None:
        if isinstance(exc, requests.exceptions.Timeout):
            return f"TMDB timed out loading {context}"
        if isinstance(exc, requests.exceptions.ConnectionError):
            return f"couldn't reach TMDB for {context} (network/DNS, or TMDB is down)"
        return f"TMDB request for {context} failed: {exc}"
    if status == 401:
        return "TMDB rejected the API key (HTTP 401)"
    if status == 429:
        return f"TMDB rate-limited loading {context} (HTTP 429)"
    if status in (500, 502, 503, 504):
        return f"TMDB temporarily unavailable loading {context} (HTTP {status})"
    return f"TMDB returned HTTP {status} loading {context}"


def log_level(*, exc: Exception | None = None, status: int | None = None):
    """Pick the log fn for a failed TMDB call, or None to skip logging.

    404 just means the resource isn't on TMDB (stale/missing id) — benign and handled by the caller,
    so it isn't logged (it was spamming the console as a MONITOR warning during normal Maker card use).
    Outage-class failures (transport error / 5xx) log as ERROR; the rest (401/429/other 4xx) as WARNING."""
    if status == 404:
        return None
    if exc is not None or status in (500, 502, 503, 504):
        return log_error
    return log_warning


def log_failure(reason: str, *, level, exc: Exception | None = None) -> None:
    if level is None:
        return
    detail = f"{reason}: {exc}" if exc is not None else reason
    level(LogTags.MONITOR, detail)


# Short-lived cache for TMDB reads that a page repeats. Maker cards fetch details and an
# overview each, so a 50-card list is ~100 calls — and revisiting the page repeated every one.
# Opt-in per call site (cache_ttl): scan paths that must see fresh data don't pass one.
DETAIL_TTL = 10 * 60      # details/overviews/artwork lists
OVERVIEW_TTL = 24 * 60 * 60   # description text rarely changes; unmatched tabs fetch it in bulk
_CACHE_MAX = 512
_cache: dict[str, tuple[float, dict[str, Any]]] = {}
_cache_lock = threading.Lock()


def _cache_key(path: str, params: dict[str, Any]) -> str:
    # The api_key is constant per install and shouldn't sit in a cache key.
    rest = sorted((k, str(v)) for k, v in params.items() if k != "api_key")
    return f"{path}?{rest}"


def _cache_get(key: str) -> dict[str, Any] | None:
    with _cache_lock:
        hit = _cache.get(key)
        if not hit:
            return None
        if hit[0] <= time.monotonic():
            _cache.pop(key, None)
            return None
        return hit[1]


def _cache_put(key: str, value: dict[str, Any], ttl: float) -> None:
    with _cache_lock:
        if len(_cache) >= _CACHE_MAX:
            now = time.monotonic()
            for stale in [k for k, v in _cache.items() if v[0] <= now]:
                _cache.pop(stale, None)
            while len(_cache) >= _CACHE_MAX:
                _cache.pop(next(iter(_cache)))   # oldest insert first
        _cache[key] = (time.monotonic() + ttl, value)


def fetch_json(path: str, params: dict[str, Any], context: str, timeout: int = 10, cache_ttl: float = 0) -> dict[str, Any]:
    """Low-level TMDB GET: logs + raises TmdbUpstreamError on any failure, else returns the parsed JSON dict.

    A 429 (rate limit) is asked again by the client's rule for a busy TMDB before giving up, so
    a brief throttle doesn't fail the request outright.

    ``cache_ttl`` > 0 serves a recent identical response instead of calling out again."""
    cache_key = _cache_key(path, params) if cache_ttl else ""
    if cache_key:
        cached = _cache_get(cache_key)
        if cached is not None:
            return cached

    try:
        data = tmdb.read(path, params, timeout=timeout, retry=tmdb.RETRY_WHEN_BUSY)
    except tmdb.TmdbError as err:
        if err.status is None:
            reason = failure_reason(context, exc=err.__cause__)
            log_failure(reason, level=log_error, exc=err.__cause__)
            raise TmdbUpstreamError(reason)
        if err.status != 200:
            reason = failure_reason(context, status=err.status)
            log_failure(reason, level=log_level(status=err.status))
            raise TmdbUpstreamError(reason, status=err.status)
        reason = f"TMDB sent an unreadable (non-JSON) response loading {context}"
        log_failure(reason, level=log_error)
        raise TmdbUpstreamError(reason)
    result = data if isinstance(data, dict) else {}
    if cache_key:
        _cache_put(cache_key, result, cache_ttl)
    return result


def fetch_other_ids(tmdb_id: int, media_type: str, api_key: str) -> tuple[str | None, int | None]:
    """Fetch IMDB and TVDB IDs from TMDB external_ids endpoint (best-effort). Returns (imdb_id, tvdb_id)."""
    if media_type not in TMDB_LIBRARY_TYPES:
        return None, None
    try:
        data = fetch_json(tmdb.other_ids_path(media_type, tmdb_id), {"api_key": api_key}, "external IDs", timeout=8)
    except TmdbUpstreamError:
        return None, None
    return tmdb.other_ids(data)
