"""TMDB: its addresses, and the one way a request is sent to its API.

Every caller builds its TMDB addresses here and sends its API requests through ``get``, so the
shared rate limit and the rejected-key warning are in one place. What a caller makes of the
answer (retries, a 404, its own errors and caches) stays with the caller.
"""
import re
from typing import Any, Optional

import requests

from core.rate_limiter import tmdb_bucket
from services.rejected_keys import note_tmdb_response

TMDB_API = "https://api.themoviedb.org/3"
TMDB_IMAGES = "https://image.tmdb.org/t/p"
TMDB_SITE = "https://www.themoviedb.org"

# A list's page address as the app keeps it, and one to show as an example
TMDB_LIST = re.compile(rf"^{re.escape(TMDB_SITE)}/list/\d+$")
TMDB_LIST_EXAMPLE = f"{TMDB_SITE}/list/12345"


def get(path: str, params: dict[str, Any], *, timeout: float, limited: bool = True, note_key: bool = True,
        session: Optional[requests.Session] = None) -> requests.Response:
    """Send one request to TMDB's API and hand back the answer as it came.

    ``params`` carries the ``api_key``. ``limited=False`` skips the wait on the shared rate limit and
    ``note_key=False`` the warning about a rejected key."""
    if limited:
        tmdb_bucket.acquire()
    sender = session if session is not None else requests
    response = sender.get(f"{TMDB_API}{path}", params=params, timeout=timeout)
    if note_key:
        note_tmdb_response(response, str(params.get("api_key") or ""))
    return response


def image_url(file_path: Any, size: str = "original") -> str:
    """Where TMDB serves an image, from the file path its API gives (it starts with a slash)."""
    return f"{TMDB_IMAGES}/{size}{file_path}"


def page_url(kind: str, tmdb_id: Any) -> str:
    """The page of a movie, tv show, collection or list on TMDB's own site."""
    return f"{TMDB_SITE}/{kind}/{tmdb_id}"


def tmdb_list_address(value: str) -> str:
    """A TMDB list as it is kept: its address, from that or from just its number."""
    text = str(value or "").strip()
    found = re.fullmatch(r"(?:https?://(?:www\.)?themoviedb\.org/list/)?(\d+)(?:[-/?#].*)?", text, flags=re.I)
    return page_url("list", found.group(1)) if found else text
