"""TMDB: its addresses, and the one way its API is asked and its answer read.

Every caller builds its TMDB addresses here and asks the API through ``read``, so the shared rate
limit, the rejected-key warning, the reading of an answer and the rules for asking again are in
one place. What a caller makes of a failure (a 404, its own errors and caches) stays with the
caller.
"""
import re
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Callable, Iterator, Optional

import requests
from sqlalchemy.orm import Session

from core.rate_limiter import tmdb_bucket
from models.setting import get_setting
from services.rejected_keys import note_tmdb_response
from util.media_types import TMDB_LIBRARY_TYPES

TMDB_API = "https://api.themoviedb.org/3"
TMDB_IMAGES = "https://image.tmdb.org/t/p"
TMDB_SITE = "https://www.themoviedb.org"

# A list's page address as the app keeps it, and one to show as an example
TMDB_LIST = re.compile(rf"^{re.escape(TMDB_SITE)}/list/\d+$")
TMDB_LIST_EXAMPLE = f"{TMDB_SITE}/list/12345"

# The requests library names the whole address, key included, in the text of a failure
_KEY_IN_ADDRESS = re.compile(r"api_key=[^&\s]+")


def _without_key(text: str) -> str:
    return _KEY_IN_ADDRESS.sub("api_key=***", text)


# The setting the TMDB API key is saved under
KEY_SETTING = "tmdb_api_key"


def saved_key(db: Session) -> str:
    """The TMDB API key saved in Settings, trimmed; empty when none is saved."""
    setting = get_setting(db, KEY_SETTING)
    return str((setting.value if setting else "") or "").strip()


# The connection each thread keeps open, while it is inside kept_connection()
_kept = threading.local()


@contextmanager
def kept_connection() -> Iterator[None]:
    """What the calling thread asks of TMDB inside goes over one connection, kept open from ask to ask."""
    with requests.Session() as session:
        before, _kept.session = getattr(_kept, "session", None), session
        try:
            yield
        finally:
            _kept.session = before


def get(path: str, params: dict[str, Any], *, timeout: float, session: Optional[requests.Session] = None) -> requests.Response:
    """Send one request to TMDB's API and hand back the answer as it came.

    ``params`` carries the ``api_key``. Every request waits its turn on the shared rate limit, a
    rejected key is warned about, and the key is blanked in the text of any failure."""
    tmdb_bucket.acquire()
    sender = session if session is not None else getattr(_kept, "session", None) or requests
    try:
        response = sender.get(f"{TMDB_API}{path}", params=params, timeout=timeout)
    except requests.RequestException as exc:
        # The error under it names the address too, so it is left out of what is shown
        exc.args = (_without_key(str(exc)),)
        raise exc from None
    if isinstance(getattr(response, "url", None), str):
        # raise_for_status builds its text from this
        response.url = _without_key(response.url)
    note_tmdb_response(response, str(params.get("api_key") or ""))
    return response


class TmdbError(Exception):
    """TMDB gave nothing to use: no answer, an error status, or an answer that cannot be read."""

    def __init__(self, message: str, *, status: Optional[int] = None, retry_after: Optional[float] = None) -> None:
        super().__init__(message)
        # The status TMDB answered with; None when it did not answer
        self.status = status
        # The seconds TMDB asked to wait, in its Retry-After; None when it named none
        self.retry_after = retry_after


@dataclass(frozen=True)
class Retry:
    """One caller's rule for asking again after a failure."""

    sends: int  # how many times a request is sent at most
    no_answer: tuple[type[BaseException], ...]  # the failed sends that are tried again
    statuses: frozenset[int]  # the error statuses that are tried again
    wait: Callable[[int, TmdbError], float]  # seconds to wait first, the tries so far counted from 0

    def covers(self, error: TmdbError) -> bool:
        if error.status is None:
            return isinstance(error.__cause__, self.no_answer)
        return error.status in self.statuses


# The maker tools: only when TMDB says it is busy, waiting as long as it asks, 10 seconds at most
RETRY_WHEN_BUSY = Retry(
    sends=3, no_answer=(), statuses=frozenset({429}),
    wait=lambda tries, error: min(max(error.retry_after or 0.0, 0.5 * (tries + 1)), 10.0),
)
# An IDarr run and a run's collection lookups: also when TMDB is not reached or is down, waiting half a second, then one
RETRY_IN_A_RUN = Retry(
    sends=3, no_answer=(requests.exceptions.Timeout, requests.exceptions.ConnectionError),
    statuses=frozenset({429, 500, 502, 503, 504}),
    wait=lambda tries, error: 0.5 * 2 ** tries,
)
# The artwork finder: any failed send and any error status but a 404, waiting half a second, then
# one; a busy TMDB is given as long as it asks, between 1 and 10 seconds (2 when it names none)
RETRY_UNLESS_MISSING = Retry(
    sends=3, no_answer=(requests.RequestException,), statuses=frozenset(range(400, 600)) - {404},
    wait=lambda tries, error: (min(max(2.0 if error.retry_after is None else error.retry_after, 1.0), 10.0)
                               if error.status == 429 else 0.5 * (tries + 1)),
)


# A run takes TMDB to be down once this many of its requests in a row failed, each after its tries
DOWN_AFTER_FAILURES_IN_A_ROW = 8


def _retry_after(response: Any) -> Optional[float]:
    try:
        return float(response.headers.get("Retry-After"))
    except Exception:
        return None


def _read_once(path: str, params: dict[str, Any], *, timeout: float, session: Optional[requests.Session]) -> Any:
    response = None
    try:
        response = get(path, params, timeout=timeout, session=session)
        response.raise_for_status()
        return response.json()
    except Exception as exc:
        # Whatever failed, its text is handed on without the key
        raise TmdbError(_without_key(str(exc)), status=getattr(response, "status_code", None), retry_after=_retry_after(response)) from exc


def read(path: str, params: dict[str, Any], *, timeout: float, session: Optional[requests.Session] = None,
         retry: Optional[Retry] = None) -> Any:
    """Ask TMDB's API and hand back what it said, read from its JSON.

    Anything else raises ``TmdbError``, with the failure's own text (the key blanked) and the
    status TMDB gave. With ``retry``, a failure that rule covers is asked again first."""
    tries = 0
    while True:
        try:
            return _read_once(path, params, timeout=timeout, session=session)
        except TmdbError as error:
            tries += 1
            if retry is None or tries >= retry.sends or not retry.covers(error):
                raise
            time.sleep(retry.wait(tries - 1, error))


# TMDB's name for the ids a title has at other services, in an address and as a part added to a title's own answer
OTHER_IDS = "external_ids"


def other_ids_path(kind: str, tmdb_id: Any) -> str:
    """The path that asks for the ids a movie or show ("movie" or "tv") has at other services, IMDb and TheTVDB among them."""
    return f"/{kind}/{tmdb_id}/{OTHER_IDS}"


def other_ids(answer: Any) -> tuple[Optional[str], Optional[int]]:
    """The IMDb id and the TVDB id in an answer about a title's other ids, None for one the title does not have.

    An IMDb id is text that is not empty; a TVDB id is a whole number above zero, also when it came as digits."""
    if not isinstance(answer, dict):
        return None, None
    imdb, tvdb = answer.get("imdb_id"), answer.get("tvdb_id")
    if isinstance(tvdb, str) and tvdb.isdecimal():
        tvdb = int(tvdb)
    return (
        imdb.strip() or None if isinstance(imdb, str) else None,
        tvdb if isinstance(tvdb, int) and not isinstance(tvdb, bool) and tvdb > 0 else None,
    )


def find_request(source: str, value: Any) -> tuple[str, dict[str, str]]:
    """The path and the parameters that ask which titles carry another service's id, "imdb" or "tvdb"."""
    return f"/find/{value}", {"external_source": f"{source}_id"}


def id_to_find_by(imdb_id: Any, tvdb_id: Any) -> tuple[str, Any]:
    """The id a title is found by: its IMDb id when it has one, else its TVDB id."""
    return ("imdb", imdb_id) if imdb_id else ("tvdb", tvdb_id)


def _found(answer: Any, kind: str) -> list:
    hits = answer.get(f"{kind}_results") if isinstance(answer, dict) and kind in TMDB_LIBRARY_TYPES else None
    return hits if isinstance(hits, list) else []


def first_found(answer: Any, kind: str) -> Optional[dict[str, Any]]:
    """The first movie or show ("movie" or "tv") in the answer to a find, or None."""
    hits = _found(answer, kind)
    return hits[0] if hits and isinstance(hits[0], dict) else None


def first_found_of_any_kind(answer: Any, wanted: str) -> tuple[Optional[str], Optional[dict[str, Any]]]:
    """The first title in the answer to a find with the kind it is, or (None, None).

    One of the wanted kind when there is one, else the first of the other kind, a movie before a show."""
    for kind in (wanted, *TMDB_LIBRARY_TYPES):
        if _found(answer, kind):
            hit = first_found(answer, kind)
            return (kind, hit) if hit is not None else (None, None)
    return None, None


# The parameter that keeps a search for a kind to one year; a movie counts when any of its releases was in it
_SEARCH_YEAR = {"movie": "year", "tv": "first_air_date_year", "multi": "year"}


def search_request(kind: str, name: Any, year: Any = None, **more: Any) -> tuple[str, dict[str, Any]]:
    """The path and the parameters that ask what TMDB has of a kind under a name, in a year when one is given.

    Only movies, shows and the two together ("movie", "tv", "multi") are kept to a year; `more` is sent as it is."""
    asked = {"query": name, **more}
    if year and kind in _SEARCH_YEAR:
        asked[_SEARCH_YEAR[kind]] = year
    return f"/search/{kind}", asked


def search_requests(kind: str, name: Any, year: Any = None, **more: Any) -> list[tuple[str, dict[str, Any]]]:
    """The searches to ask in turn until one finds something: in the year when one is given, then without it."""
    in_year, in_any = search_request(kind, name, year, **more), search_request(kind, name, **more)
    return [in_any] if in_year == in_any else [in_year, in_any]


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
