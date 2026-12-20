"""The maker tools' title search: TMDB's results for what was typed, the title a carried id names first, and a collection's movies."""
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from api.maker_shared import _tmdb_get_json
from core.logging import LogTags, log_debug
from database import get_db
from services import maker_tmdb
from services import tmdb
from util.media_types import TMDB_LIBRARY_TYPES, TMDB_TYPES

router = APIRouter(prefix="/api/maker-tools", tags=["maker-tools"])


class TmdbSearchResult(BaseModel):
    tmdb_id: int
    media_type: Literal[*TMDB_TYPES]
    title: str
    year: str
    overview: str
    poster_url: str
    homepage: str
    imdb_id: str | None
    tvdb_id: int | None
    # True when resolved directly from a carried *arr id (exact, language-independent)
    # rather than from the fuzzy title search — pinned to the top of the results.
    auto_matched: bool


_YEAR_SUFFIX_RE = re.compile(r"\s+\(?(\d{4})\)?$")


def _tmdb_result_from_detail(detail: dict[str, Any], media_type: str, api_key: str,
                            fallback_imdb: str | None, fallback_tvdb: int | None) -> TmdbSearchResult | None:
    """Build a TmdbSearchResult from a TMDB detail/find object, enriching external IDs."""
    if not isinstance(detail, dict) or not isinstance(detail.get("id"), int):
        return None
    rid = int(detail["id"])
    if media_type == "movie":
        title = str(detail.get("title") or detail.get("original_title") or "Unknown")
        raw_date = str(detail.get("release_date") or "")
        homepage = tmdb.page_url("movie", rid)
    elif media_type == "tv":
        title = str(detail.get("name") or detail.get("original_name") or "Unknown")
        raw_date = str(detail.get("first_air_date") or "")
        homepage = tmdb.page_url("tv", rid)
    else:  # collection
        title = str(detail.get("name") or detail.get("original_name") or "Unknown")
        raw_date = ""
        homepage = tmdb.page_url("collection", rid)
    poster_path = str(detail.get("poster_path") or "")
    imdb_out, tvdb_out = fallback_imdb, fallback_tvdb
    if media_type in TMDB_LIBRARY_TYPES:
        ext_imdb, ext_tvdb = maker_tmdb.fetch_other_ids(rid, media_type, api_key)
        imdb_out = ext_imdb or fallback_imdb
        tvdb_out = ext_tvdb or fallback_tvdb
    return TmdbSearchResult(
        tmdb_id=rid,
        media_type=media_type,
        title=title,
        year=raw_date[:4] if len(raw_date) >= 4 else "",
        overview=str(detail.get("overview") or ""),
        poster_url=tmdb.image_url(poster_path, "w185") if poster_path else "",
        homepage=homepage,
        imdb_id=imdb_out,
        tvdb_id=tvdb_out,
        auto_matched=True,
    )


def _resolve_tmdb_by_id(filter_type: str, tmdb_id: int | None, tvdb_id: int | None,
                        imdb_id: str | None, api_key: str) -> TmdbSearchResult | None:
    """Resolve the exact TMDB entity from a carried tmdb/tvdb/imdb id (best-effort).

    Direct tmdb_id lookup is exact and language-independent; /find on tvdb_id/imdb_id
    matches on the stable numeric id, so foreign titles whose TVDB English name is
    absent from TMDB still resolve. Returns None on any failure (title search still runs).
    """
    entity = filter_type if filter_type in TMDB_TYPES else None
    try:
        if tmdb_id and entity:
            detail = maker_tmdb.fetch_json(
                f"/{entity}/{tmdb_id}",
                {"api_key": api_key}, "id lookup", timeout=8,
            )
            return _tmdb_result_from_detail(detail, entity, api_key, imdb_id, tvdb_id)
        # /find supports movie/tv only (not collections); needs a known entity to pick a side.
        if (tvdb_id or imdb_id) and entity in TMDB_LIBRARY_TYPES:
            path, asked = tmdb.find_request(*tmdb.id_to_find_by(imdb_id, tvdb_id))
            find_data = maker_tmdb.fetch_json(path, {"api_key": api_key, **asked}, "id lookup", timeout=8)
            kind, hit = tmdb.first_found_of_any_kind(find_data, entity)
            if hit is not None:
                # A title TMDB has as the other kind is listed as that kind, without the asked kind's TVDB id
                return _tmdb_result_from_detail(hit, kind, api_key, imdb_id, tvdb_id if kind == entity else None)
    except maker_tmdb.TmdbUpstreamError:
        return None
    return None


def _search_result_from_item(item: dict[str, Any], media_type: str) -> TmdbSearchResult | None:
    """Normalize a raw TMDB search/detail object into a TmdbSearchResult (external ids not filled)."""
    tmdb_id = int(item.get("id") or 0)
    if not tmdb_id:
        return None
    if media_type == "movie":
        title = str(item.get("title") or item.get("original_title") or "Unknown")
        raw_date = str(item.get("release_date") or "")
        homepage = tmdb.page_url("movie", tmdb_id)
    elif media_type == "tv":
        title = str(item.get("name") or item.get("original_name") or "Unknown")
        raw_date = str(item.get("first_air_date") or "")
        homepage = tmdb.page_url("tv", tmdb_id)
    else:  # collection
        title = str(item.get("name") or item.get("original_name") or "Unknown")
        raw_date = ""
        homepage = tmdb.page_url("collection", tmdb_id)
    poster_path = str(item.get("poster_path") or "")
    return TmdbSearchResult(
        tmdb_id=tmdb_id,
        media_type=media_type,
        title=title,
        year=raw_date[:4] if len(raw_date) >= 4 else "",
        overview=str(item.get("overview") or ""),
        poster_url=tmdb.image_url(poster_path, "w185") if poster_path else "",
        homepage=homepage,
        imdb_id=None,
        tvdb_id=None,
        auto_matched=False,
    )


def _enrich_external_ids(results: list[TmdbSearchResult], api_key: str) -> None:
    """Fill imdb/tvdb ids for movie and tv results in parallel (in place, best-effort)."""
    targets = [(i, r) for i, r in enumerate(results) if r.media_type in TMDB_LIBRARY_TYPES]
    if not targets:
        return
    with ThreadPoolExecutor(max_workers=10) as pool:
        future_map = {
            pool.submit(maker_tmdb.fetch_other_ids, r.tmdb_id, r.media_type, api_key): i
            for i, r in targets
        }
        for future in as_completed(future_map):
            idx = future_map[future]
            try:
                ext_imdb, ext_tvdb = future.result()
                results[idx] = results[idx].model_copy(update={"imdb_id": ext_imdb, "tvdb_id": ext_tvdb})
            except Exception as e:
                log_debug(LogTags.MODULE, f"Failed to enrich external IDs for result idx={idx}: {e}")


@router.get("/tmdb/search", response_model=list[TmdbSearchResult])
def tmdb_search(q: str, type: str = "all", tmdb_id: int | None = None, tvdb_id: int | None = None,
                imdb_id: str | None = None, db: Session = Depends(get_db)) -> list[TmdbSearchResult]:
    """Proxy a TMDB search and return normalized results with external IDs.

    type: 'all' | 'movie' | 'tv' | 'collection'

    When tmdb_id/tvdb_id/imdb_id is supplied, the exact entity is resolved by id and
    pinned to the top of the results (language-independent — fixes foreign titles).

    A trailing 4-digit year in the query, with or without parentheses
    (e.g. "The Office 2005" or "The Office (2005)"), is automatically
    extracted and passed as the appropriate TMDB year filter parameter.
    """
    query = q.strip()
    if not query:
        return []

    api_key = tmdb.saved_key(db)
    if not api_key:
        raise HTTPException(status_code=400, detail="TMDB API key not configured. Add it in Settings → General → API Keys.")

    filter_type = str(type or "all").strip().lower()
    if filter_type not in ("all", *TMDB_TYPES):
        filter_type = "all"

    # Carried *arr ids, kept for the pin step at the end.
    req_tmdb_id, req_tvdb_id = tmdb_id, tvdb_id
    req_imdb_id = imdb_id.strip() if isinstance(imdb_id, str) and imdb_id.strip() else None

    # Extract a trailing year from the query string and pass it as a structured param
    year_param: str | None = None
    year_match = _YEAR_SUFFIX_RE.search(query)
    if year_match:
        candidate = int(year_match.group(1))
        current_year = datetime.now().year
        if 1880 <= candidate <= current_year + 5:
            year_param = str(candidate)
            query = query[: year_match.start()]

    raw_items: list[dict[str, Any]] = []

    def _fetch_page(kind: str) -> list[dict[str, Any]]:
        results: Any = []
        for path, asked in tmdb.search_requests(kind, query, year_param, language="en-US", page=1):
            results = _tmdb_get_json(path, {"api_key": api_key, **asked}, "search results").get("results", [])
            if results:
                break
        return results if isinstance(results, list) else []

    if filter_type == "all":
        multi_items = _fetch_page("multi")
        for item in multi_items:
            mt = str(item.get("media_type") or "")
            if mt in TMDB_LIBRARY_TYPES:
                raw_items.append(item)
        collection_items = _fetch_page("collection")
        for item in collection_items:
            item["media_type"] = "collection"
            raw_items.append(item)
    elif filter_type == "movie":
        items = _fetch_page("movie")
        for item in items:
            item["media_type"] = "movie"
            raw_items.extend([item])
    elif filter_type == "tv":
        items = _fetch_page("tv")
        for item in items:
            item["media_type"] = "tv"
            raw_items.extend([item])
    elif filter_type == "collection":
        items = _fetch_page("collection")
        for item in items:
            item["media_type"] = "collection"
            raw_items.extend([item])

    # Build base results
    results: list[TmdbSearchResult] = []
    for item in raw_items:
        result = _search_result_from_item(item, str(item.get("media_type") or ""))
        if result:
            results.append(result)

    _enrich_external_ids(results, api_key)

    # Pin the exact id-resolved entity (from carried *arr refs) to the top so the UI
    # surfaces it first; drop any duplicate from the fuzzy title results.
    if req_tmdb_id or req_tvdb_id or req_imdb_id:
        id_match = _resolve_tmdb_by_id(filter_type, req_tmdb_id, req_tvdb_id, req_imdb_id, api_key)
        if id_match:
            results = [id_match] + [
                r for r in results
                if not (r.tmdb_id == id_match.tmdb_id and r.media_type == id_match.media_type)
            ]

    return results


@router.get("/tmdb/collection-movies", response_model=list[TmdbSearchResult])
def tmdb_collection_movies(tmdb_id: int, db: Session = Depends(get_db)) -> list[TmdbSearchResult]:
    """The movies in a TMDB collection, oldest release first, as maker-card items."""
    if tmdb_id <= 0:
        raise HTTPException(status_code=400, detail="tmdb_id is required")
    api_key = tmdb.saved_key(db)
    if not api_key:
        raise HTTPException(status_code=400, detail="TMDB API key not configured. Add it in Settings → General → API Keys.")
    detail = _tmdb_get_json(f"/collection/{tmdb_id}",
                            {"api_key": api_key, "language": "en-US"}, "collection movies", cache_ttl=maker_tmdb.DETAIL_TTL)
    parts = [p for p in (detail.get("parts") or []) if isinstance(p, dict)]
    parts.sort(key=lambda p: str(p.get("release_date") or "9999"))
    results = [r for r in (_search_result_from_item(p, "movie") for p in parts) if r]
    _enrich_external_ids(results, api_key)
    return results
