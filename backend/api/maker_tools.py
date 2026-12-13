import base64
import os
import re
import threading
import time
import traceback
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from io import BytesIO
from pathlib import Path
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Response
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, field_validator
from sqlalchemy import or_
from sqlalchemy.orm import Session

from api.maker_export import _fetch_tmdb_image_bytes, _is_export_ref_valid, _normalize_psd_style, _validate_psd_filename
from api.maker_shared import _content_disposition, _tmdb_get_json, _tmdb_raise_http
from core.auth import mint_psd_access_token
from core.logging import LogTags, log_debug, log_error, log_user_action, log_warning
from database import get_db
from models.drive import Drive
from services import maker_tmdb
from services import tmdb
from services import gemini_kept
from util.data.extract import TMDB_TAG_RE, TVDB_TAG_RE
from util.image_sources import BROWSE_SOURCES
from util.media_types import TMDB_LIBRARY_TYPES, TMDB_TYPES
from util.poster_styles import drive_style

router = APIRouter(prefix="/api/maker-tools", tags=["maker-tools"])

_LIKE_UNSAFE_RE = re.compile(r'[<>:"/\\|?*%\x00-\x1f]')


class TmdbSearchResult(BaseModel):
    tmdb_id: int
    media_type: str  # "movie" | "tv" | "collection"
    title: str
    year: str
    overview: str
    poster_url: str
    homepage: str
    imdb_id: str | None = None
    tvdb_id: int | None = None
    # True when resolved directly from a carried *arr id (exact, language-independent)
    # rather than from the fuzzy title search — pinned to the top of the results.
    auto_matched: bool = False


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


# ---------------------------------------------------------------------------
# TMDB poster availability check (local drive DB)
# ---------------------------------------------------------------------------

_SEASON_RE = re.compile(r"[-\u2013]\s*season\s+(\d+)", re.IGNORECASE)
_SPECIALS_RE = re.compile(r"[-\u2013]\s*specials\b", re.IGNORECASE)
_TVDB_RE = re.compile(r"\{tvdb-", re.IGNORECASE)


def _is_tv_filename(file_name: str) -> bool:
    """Return True if the filename looks like a TV show file (has tvdb tag or season marker)."""
    return bool(_TVDB_RE.search(file_name) or _SEASON_RE.search(file_name) or _SPECIALS_RE.search(file_name))


def _matches_media_type(file_name: str, media_type: str) -> bool:
    """Guard against TMDB ID collisions across media type namespaces.

    Movie and TV TMDB IDs are independent — the same number can exist in both.
    TV files always carry a {tvdb-} tag or a season marker; movie files don't.
    Collections have no reliable marker so we accept them unconditionally.
    People are their own id namespace and drive files are never attributed to one.
    """
    if media_type == "person":
        return False
    if not media_type or media_type == "collection":
        return True
    is_tv = _is_tv_filename(file_name)
    return is_tv if media_type == "tv" else not is_tv


class PosterCheckItem(BaseModel):
    tmdb_id: int = 0
    tvdb_id: int = 0      # a show TMDB doesn't carry is keyed and matched by this instead
    title: str
    year: str = ""
    media_type: str = ""  # "movie" | "tv" | "collection" ("person" never matches)

    # Cards send whatever the item carries, so a missing id arrives as null.
    @field_validator("tmdb_id", "tvdb_id", mode="before")
    @classmethod
    def _null_id_is_none(cls, v):
        return 0 if v is None else v


class PosterCheckRequest(BaseModel):
    items: list[PosterCheckItem]


def poster_check_key(tmdb_id: int | None, tvdb_id: int | None) -> str | None:
    """The result key for one item: its TMDB id, else its TheTVDB id. Mirrored in the client."""
    if tmdb_id and int(tmdb_id) > 0:
        return f"tmdb-{int(tmdb_id)}"
    if tvdb_id and int(tvdb_id) > 0:
        return f"tvdb-{int(tvdb_id)}"
    return None


def _collect_style_seasons(
    rows: list[tuple],
    media_type: str,
    year: str,
    expected_tmdb_id: int | None = None,
    expected_tvdb_id: int | None = None,
) -> dict[str, set[int]]:
    """Build a mapping of style_label -> {season_numbers} from (Poster, Drive) rows.

    Every matched style is present as a key; the season set is empty for non-TV items.
    When expected_tmdb_id / expected_tvdb_id is provided, any file that carries that kind of
    id tag must carry the expected value — this double-checks title-fallback matches against
    the actual ids so a file for a different title can't trigger a false positive. Files with
    no embedded tag are always accepted (they are the intended target of the fallback for
    legacy untagged posters).
    """
    style_seasons: dict[str, set[int]] = {}
    for poster, drive in rows:
        if year and year not in poster.file_name:
            continue
        if not _matches_media_type(poster.file_name, media_type):
            continue
        if expected_tmdb_id is not None:
            m = TMDB_TAG_RE.search(poster.file_name)
            if m and int(m.group(1)) != expected_tmdb_id:
                continue
        if expected_tvdb_id is not None:
            m = TVDB_TAG_RE.search(poster.file_name)
            if m and int(m.group(1)) != expected_tvdb_id:
                continue
        style = drive_style(drive)
        if style not in style_seasons:
            style_seasons[style] = set()
        if media_type == "tv":
            if _SPECIALS_RE.search(poster.file_name):
                style_seasons[style].add(0)
            else:
                m = _SEASON_RE.search(poster.file_name)
                if m:
                    style_seasons[style].add(int(m.group(1)))
    return style_seasons


@router.post("/tmdb/poster-check")
def tmdb_poster_check(
    payload: PosterCheckRequest,
    db: Session = Depends(get_db),
) -> dict[str, list[dict[str, Any]]]:
    """Check the local poster database for matching files for a list of items.

    Every synced drive counts, subscribed or not: a group schedule syncs drives the user never
    subscribed to, and those files are on disk all the same. Only a drive whose folder and index
    are gone drops out (the drive list clears its sync date then).

    Primary match: indexed lookup on the extracted tmdb_id column (collision-safe via the
    media type guard). Fallback match, batched into one scan: a {tvdb-N} tag for the item's
    TheTVDB id (a show TMDB doesn't carry has nothing else), or a filename starting with
    title + year for legacy files synced before tmdb_id existed or files with no embedded id.

    Returns a mapping of poster_check_key -> list of {style, seasons} objects, one per drive
    style found. Items with neither id are skipped.
    """
    from models.poster import Poster

    result: dict[str, list[dict[str, Any]]] = {}
    items: list[tuple[str, PosterCheckItem]] = []
    for it in payload.items:
        key = poster_check_key(it.tmdb_id, it.tvdb_id)
        if key and it.title.strip():
            items.append((key, it))
    if not items:
        return result

    def _emit(key: str, style_seasons: dict[str, set[int]]) -> None:
        if style_seasons:
            result[key] = [
                {"style": style, "seasons": sorted(style_seasons[style])}
                for style in sorted(style_seasons.keys())
            ]

    # ── Primary: one indexed lookup for every TMDB ID in the batch ──────────
    ids = list({it.tmdb_id for _, it in items if it.tmdb_id > 0})
    rows_by_id: dict[int, list[tuple]] = {}
    if ids:
        for poster, drive in (
            db.query(Poster, Drive)
            .join(Drive, Poster.drive_id == Drive.drive_id)
            .filter(Poster.tmdb_id.in_(ids), Drive.last_synced.isnot(None))
            .all()
        ):
            rows_by_id.setdefault(poster.tmdb_id, []).append((poster, drive))

    # ── Fallback: {tvdb-N} tag or title + year, batched into one scan ───────
    unmatched: list[tuple[str, PosterCheckItem, str]] = []
    for key, item in items:
        style_seasons = _collect_style_seasons(rows_by_id.get(item.tmdb_id, []), item.media_type, item.year)
        if style_seasons:
            _emit(key, style_seasons)
            continue
        safe_title = " ".join(_LIKE_UNSAFE_RE.sub("", item.title.strip()).split()).strip()
        if safe_title or item.tvdb_id > 0:
            unmatched.append((key, item, safe_title))

    if unmatched:
        clauses = []
        for _, item, safe_title in unmatched:
            if safe_title:
                clauses.append(Poster.file_name.ilike(safe_title.replace("_", r"\_") + " (%", escape="\\"))
            if item.tvdb_id > 0:
                clauses.append(Poster.file_name.ilike(f"%{{tvdb-{item.tvdb_id}}}%"))
        fallback_rows = (
            db.query(Poster, Drive)
            .join(Drive, Poster.drive_id == Drive.drive_id)
            .filter(or_(*clauses), Drive.last_synced.isnot(None))
            .all()
        )
        for key, item, safe_title in unmatched:
            prefix = f"{safe_title} (".lower() if safe_title else None
            tag = f"{{tvdb-{item.tvdb_id}}}" if item.tvdb_id > 0 else None
            item_rows = [
                (p, d) for (p, d) in fallback_rows
                if (prefix and p.file_name.lower().startswith(prefix))
                or (tag and tag in p.file_name.lower())
            ]
            _emit(key, _collect_style_seasons(item_rows, item.media_type, item.year,
                                              expected_tmdb_id=item.tmdb_id or None,
                                              expected_tvdb_id=item.tvdb_id or None))

    return result


class GeminiImageRequest(BaseModel):
    path: str                        # TMDB file_path ('/abc.jpg') or absolute TVDB / fanart.tv / Apple TV URL
    operation: str = "remove_text"   # remove_text | extract_logo
    role: str = "poster"             # poster | backdrop — names a textless download like a gallery download
    image_size: str = "2K"           # 1K | 2K | 4K, Gemini's native output grid
    model: str | None = None         # one of gemini_image.MODELS; blank = default
    prompt: str | None = None        # blank = the operation's built-in prompt
    source: str = "tmdb"             # gallery tab the image came from; a kept result goes back onto it
    title: str = ""
    media_type: str = "movie"
    year: int | None = None
    tmdb_id: int | None = None
    tvdb_id: int | None = None
    imdb_id: str | None = None
    season: int | None = None


@router.get("/gemini-image/prompts")
def gemini_image_prompts() -> dict[str, dict[str, str]]:
    """The built-in prompts per operation (detailed = the server default, simple = the plain
    alternative), so the modal can show them and let the user edit or swap."""
    from services import gemini_image
    return {op: {"detailed": gemini_image.PROMPTS[op], "simple": gemini_image.SIMPLE_PROMPTS[op]}
            for op in gemini_image.OPERATIONS}


@router.post("/gemini-image")
def gemini_image_edit(request: GeminiImageRequest, db: Session = Depends(get_db)) -> JSONResponse:
    """Experimental: Gemini redraws a gallery image without its text, or lifts its title logo out
    as a white-on-transparent PNG. The result comes back inline (base64) for the modal to show
    and download."""
    from services import artwork_finder as af
    from services import gemini_image

    if not _is_export_ref_valid(request.path):
        raise HTTPException(status_code=400, detail="Invalid image path")
    operation = request.operation.strip().lower()
    if operation not in gemini_image.OPERATIONS:
        raise HTTPException(status_code=400, detail="operation must be remove_text or extract_logo")
    api_key = gemini_image.get_gemini_key(db)
    if not api_key:
        raise HTTPException(status_code=400,
                            detail="Gemini API key not configured. Set it in Settings → General → API Keys.")
    image_size = request.image_size.strip().upper()
    if image_size not in gemini_image.IMAGE_SIZES:
        raise HTTPException(status_code=400, detail="image_size must be 1K, 2K, or 4K")
    model = (request.model or "").strip() or gemini_image.DEFAULT_MODEL
    if model not in gemini_image.MODELS:
        raise HTTPException(status_code=400, detail="Unknown Gemini image model")
    prompt = (request.prompt or "").strip()
    if len(prompt) > gemini_image.MAX_PROMPT_CHARS:
        raise HTTPException(status_code=400, detail=f"prompt must be at most {gemini_image.MAX_PROMPT_CHARS} characters")
    role = "background" if request.role in ("background", "backdrop") else "poster"

    try:
        content = _fetch_tmdb_image_bytes(request.path, "")
    except HTTPException:
        raise
    except Exception as exc:
        raise _tmdb_raise_http("image download", exc=exc)
    if not content:
        raise HTTPException(status_code=502, detail="Failed to fetch the image.")
    kwargs = dict(api_key=api_key, model=model, image_size=image_size, prompt=prompt or None)
    try:
        if operation == "extract_logo":
            result = gemini_image.extract_logo(content, **kwargs)
        else:
            result = gemini_image.remove_text(
                content, min_size=gemini_image.POSTER_MIN_SIZE if role == "poster" else None, **kwargs)
    except gemini_image.GeminiError as exc:
        log_warning(LogTags.API, f"Gemini {operation} failed for {request.path}: {exc}")
        raise HTTPException(status_code=exc.status, detail=str(exc))
    except Exception as exc:
        log_error(LogTags.API, f"Gemini {operation} crashed for {request.path}: {exc}\n{traceback.format_exc()}")
        raise HTTPException(status_code=502, detail=f"Gemini call failed: {exc}")

    # A logo takes the canonical " - logo.png" name; a redraw keeps the gallery name + " - textless".
    if operation == "extract_logo":
        name_role, season, ext, suffix, fallback = "logo", None, ".png", "", "logo.png"
    else:
        name_role, season, ext, suffix, fallback = role, request.season, ".jpg", " - textless", "textless.jpg"
    filename = fallback
    title = request.title.strip()
    if title:
        media_type = (request.media_type or "").strip().lower()
        item = af.FinderItem(title=title, year=request.year, tmdb_id=request.tmdb_id, tvdb_id=request.tvdb_id,
                             imdb_id=(request.imdb_id or None),
                             media_type=media_type if media_type in TMDB_TYPES else "movie")
        stem, _ = os.path.splitext(af.build_download_filename(item, name_role, season, ext))
        filename = f"{stem}{suffix}{ext}"

    # Park the result server-side so Keep can turn it into a gallery tile without re-uploading it.
    source = request.source.strip().lower()
    gemini_kept.sweep()
    try:
        ref = gemini_kept.save_pending(
            result["image"], ext="png" if operation == "extract_logo" else "jpg",
            key=gemini_kept.item_key(request.tmdb_id, request.tvdb_id, title),
            meta={"role": "logo" if operation == "extract_logo" else role,
                  "source": source if source in BROWSE_SOURCES else "tmdb",
                  "season": None if operation == "extract_logo" else request.season,
                  "operation": operation, "width": result["width"], "height": result["height"],
                  "download_name": filename})
    except (OSError, ValueError) as exc:
        log_warning(LogTags.API, f"Could not park the Gemini result for keeping: {exc}")
        ref = ""
    log_user_action("Edited image with Gemini", operation=operation, path=request.path, model=model,
                    image_size=image_size, elapsed_seconds=result["elapsed_seconds"], filename=filename)
    return JSONResponse({
        "operation": operation,
        "ref": ref,
        "file_url": gemini_kept.file_url(ref) if ref else "",
        "image_base64": base64.b64encode(result["image"]).decode("ascii"),
        "mime_type": result["mime_type"],
        "width": result["width"], "height": result["height"],
        "output_width": result["output_width"], "output_height": result["output_height"],
        "model": model, "image_size": image_size,
        "elapsed_seconds": result["elapsed_seconds"],
        "filename": filename,
    })


class GeminiKeepRequest(BaseModel):
    ref: str


@router.post("/gemini-image/keep")
def gemini_image_keep(request: GeminiKeepRequest) -> JSONResponse:
    """Mark a parked result as kept so the maker card lists it as a gallery tile."""
    kept = gemini_kept.keep(request.ref) if gemini_kept.is_ref(request.ref) else None
    if kept is None:
        raise HTTPException(status_code=404, detail="That Gemini image is no longer available. Run it again.")
    log_user_action("Kept Gemini image", ref=request.ref)
    return JSONResponse(kept)


@router.get("/gemini-image/kept")
def gemini_image_kept(title: str = "", tmdb_id: int | None = None, tvdb_id: int | None = None) -> JSONResponse:
    """Kept results for one title, so the gallery shows them again after a reload."""
    return JSONResponse(gemini_kept.list_kept(gemini_kept.item_key(tmdb_id, tvdb_id, title)))


@router.delete("/gemini-image/kept")
def gemini_image_delete(ref: str) -> JSONResponse:
    deleted = gemini_kept.is_ref(ref) and gemini_kept.delete(ref)
    if deleted:
        log_user_action("Removed Gemini image", ref=ref)
    return JSONResponse({"deleted": bool(deleted)})


@router.get("/gemini-image/file")
def gemini_image_file(ref: str, download: int = 0) -> Response:
    """Serve a parked or kept result for the gallery, or as a download under its canonical name."""
    path = gemini_kept.ref_path(ref) if gemini_kept.is_ref(ref) else None
    if path is None or not path.is_file():
        raise HTTPException(status_code=404, detail="Gemini image not found")
    headers = {}
    if download:
        name = (gemini_kept.read_meta(path) or {}).get("download_name") or path.name
        headers["Content-Disposition"] = _content_disposition("attachment", name)
    return FileResponse(path, media_type=gemini_kept.MIME[path.suffix.lstrip(".")], headers=headers)


# ---------------------------------------------------------------------------
# Photoshop plugin download
# ---------------------------------------------------------------------------

_PS_PLUGIN_EXCLUDE_DIRS = {"test", "__pycache__"}


def _photoshop_plugin_dir() -> Path | None:
    """Locate the bundled UXP plugin folder: /app/photoshop-posterflow in the image,
    <repo>/photoshop-posterflow when running from a checkout."""
    here = Path(__file__).resolve()
    for base in (here.parents[1], here.parents[2]):
        candidate = base / "photoshop-posterflow"
        if (candidate / "manifest.json").exists():
            return candidate
    return None


@router.get("/photoshop-plugin.ccx")
def download_photoshop_plugin() -> Response:
    """The native Photoshop panel packaged as an installable .ccx (a zip of the plugin folder
    with manifest.json at its root). Offered from the PSD settings modal so users don't need
    GitHub; double-clicking the file installs it via Creative Cloud."""
    plugin_dir = _photoshop_plugin_dir()
    if plugin_dir is None:
        raise HTTPException(status_code=404, detail="Photoshop plugin files are not bundled in this build.")
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for path in sorted(plugin_dir.rglob("*")):
            if path.is_dir():
                continue
            rel = path.relative_to(plugin_dir)
            if rel.parts[0] in _PS_PLUGIN_EXCLUDE_DIRS or path.suffix == ".md":
                continue
            zf.write(path, rel.as_posix())
    return Response(
        content=buf.getvalue(),
        media_type="application/octet-stream",
        headers={"Content-Disposition": 'attachment; filename="posterflow-photoshop.ccx"'},
    )


# ---------------------------------------------------------------------------
# Photoshop open queue
# ---------------------------------------------------------------------------
# The browser can't launch Photoshop, so the native UXP panel polls this queue: the web UI
# enqueues an exported PSD here (instead of opening Photopea) and the panel downloads + opens it.
# In-memory on purpose — the app runs a single worker and an open-request is transient; a restart
# dropping pending opens is harmless (re-export re-queues).

_PS_OPEN_QUEUE: list[dict] = []
_PS_OPEN_QUEUE_LOCK = threading.Lock()
_PS_OPEN_TTL = 600.0   # seconds an unclaimed open request stays alive


class PhotoshopQueueRequest(BaseModel):
    filename: str      # "<name>.psd" as saved in the style's export folder
    style: str = ""    # CL2K/MM2K — folder routing for download and save-back
    name: str = ""     # display/base name (no extension); defaults to the filename stem


def _prune_ps_queue(now: float) -> None:
    _PS_OPEN_QUEUE[:] = [it for it in _PS_OPEN_QUEUE if now - it["ts"] < _PS_OPEN_TTL]


@router.post("/photoshop-queue")
def enqueue_photoshop_open(payload: PhotoshopQueueRequest, db: Session = Depends(get_db)) -> Response:
    """Queue an exported PSD for the Photoshop panel to open.

    The item carries a ready-to-fetch download URL: when a password is set, a signed file-scoped
    ?token=&exp= is minted (same mechanism as the Photopea files:[url] load) since the GET route
    authenticates by token, not Bearer. Re-queuing the same file+style replaces the pending entry.
    """
    _validate_psd_filename(payload.filename)
    style = _normalize_psd_style(payload.style)
    psd_url = f"/api/maker-tools/psd-exports/{quote(payload.filename)}?style={quote(style)}"
    minted = mint_psd_access_token(db, payload.filename)
    if minted:
        token, exp = minted
        psd_url += f"&token={token}&exp={exp}"
    now = time.time()
    with _PS_OPEN_QUEUE_LOCK:
        _prune_ps_queue(now)
        _PS_OPEN_QUEUE[:] = [it for it in _PS_OPEN_QUEUE if not (it["filename"] == payload.filename and it["style"] == style)]
        _PS_OPEN_QUEUE.append({
            "filename": payload.filename,
            "style": style,
            "name": (payload.name or payload.filename[:-4]).strip(),
            "psd_url": psd_url,
            "ts": now,
        })
        pending = len(_PS_OPEN_QUEUE)
    log_user_action("Queued PSD for Photoshop", filename=payload.filename, style=style)
    return JSONResponse({"queued": True, "pending": pending})


@router.get("/photoshop-queue")
def poll_photoshop_queue(client: str = "") -> Response:
    """Return and CLAIM every pending open request (the poll empties the queue).

    Polled by the Photoshop panel every few seconds while it is open. First poller wins a given
    item, so an export is only ever opened once even with several Photoshop machines connected.
    """
    now = time.time()
    with _PS_OPEN_QUEUE_LOCK:
        _prune_ps_queue(now)
        items = [{k: it[k] for k in ("filename", "style", "name", "psd_url")} for it in _PS_OPEN_QUEUE]
        _PS_OPEN_QUEUE.clear()
    if items:
        log_user_action("Photoshop panel claimed queued PSDs", count=len(items), client=client or "unknown")
    return JSONResponse({"items": items})
