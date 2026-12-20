"""The maker tools' image browsers: what TMDB, TheTVDB, fanart.tv and Apple TV hold for a title, with the description
and the season list its card shows."""
import re
from typing import Any, Literal, Optional

import requests
from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy.orm import Session

from api.maker_shared import _content_disposition, _tmdb_get_json, _tmdb_http_error, _tmdb_raise_http
from core.logging import LogTags, log_warning
from database import get_db
from services import apple_tv
from services import fanart
from services import maker_tmdb
from services import tmdb
from services import tvdb
from util.api_models import AnswerModel
from util.id_providers import SEASON_PROVIDERS
from util.media_types import TMDB_LIBRARY_TYPES, TMDB_TYPES

router = APIRouter(prefix="/api/maker-tools", tags=["maker-tools"])


# ---------------------------------------------------------------------------
# TMDB image browser
# ---------------------------------------------------------------------------

class TmdbImage(AnswerModel):
    file_path: str          # e.g. "/abc123.jpg"
    width: int
    height: int
    language: str | None    # ISO 639-1 or None
    vote_average: float
    url_thumb: str          # w300 thumbnail
    url_full: str           # original
    origin: str | None = None   # collection logos: the member movie this came from


class TmdbImagesResponse(AnswerModel):
    posters: list[TmdbImage]
    backdrops: list[TmdbImage]
    logos: list[TmdbImage]
    # Shows only: the seasons this source holds a poster for; None when it couldn't say.
    season_posters: list[int] | None = None


class TmdbSeasonInfo(AnswerModel):
    season_number: int
    name: str
    episode_count: int    # -1 when the source couldn't say (a failed TVDB episode lookup)
    air_date: str | None = None
    poster_url: str | None = None
    # True = at least one dated episode (TVDB) or a premiere date (TMDB); False = listed but
    # fully undated (announced/TBA); None = couldn't be determined.
    has_air_date: bool | None = None


class TmdbTvDetails(AnswerModel):
    season_count: int               # preferred source, excluding specials — drives the card badge
    seasons: list[TmdbSeasonInfo]   # preferred source (TheTVDB when available)
    series_type: str | None = None  # TMDB "type": Scripted, Miniseries, Documentary, Reality, etc.
    season_source: Literal[*SEASON_PROVIDERS] = "tmdb"  # which provider the preferred season list came from
    # False when TMDB has no TV entry for the tmdb_id (or none was given) — the card then skips
    # the TMDB image tab instead of failing on it.
    tmdb_found: bool = True
    # Both providers' lists, kept separate so the gallery's season picker can follow whichever
    # source's images are being browsed. Either one can carry a season the other doesn't.
    tmdb_seasons: list[TmdbSeasonInfo] = []
    tvdb_seasons: list[TmdbSeasonInfo] = []


def _build_tmdb_images(items: list[dict[str, Any]], size_thumb: str = "w300",
                       origin: str | None = None) -> list[TmdbImage]:
    out: list[TmdbImage] = []
    for img in items:
        fp = str(img.get("file_path") or "")
        if not fp:
            continue
        out.append(TmdbImage(
            file_path=fp,
            width=int(img.get("width") or 0),
            height=int(img.get("height") or 0),
            language=str(img.get("iso_639_1") or "") or None,
            vote_average=float(img.get("vote_average") or 0),
            url_thumb=tmdb.image_url(fp, size_thumb),
            url_full=tmdb.image_url(fp),
            origin=origin,
        ))
    return out


def _collection_member_logos(collection_id: int, api_key: str, img_lang: str | None) -> list[TmdbImage]:
    """Collection logos borrowed from the first member movie by release date (the artwork finder's
    rule; TMDB has no collection logos), each tagged with ``origin`` = that movie's title.
    A failed borrow returns [] so the collection's own gallery still loads."""
    from services.artwork_finder import COLLECTION_LOGO_MOVIE_CAP

    lang_params = {"include_image_language": img_lang} if img_lang else {}
    try:
        detail = maker_tmdb.fetch_json(f"/collection/{collection_id}",
                                       {"api_key": api_key}, "collection members", cache_ttl=maker_tmdb.DETAIL_TTL)
        parts = [p for p in (detail.get("parts") or []) if isinstance(p, dict) and p.get("id")]
        parts.sort(key=lambda p: str(p.get("release_date") or "9999"))
        out: list[TmdbImage] = []
        for part in parts[:COLLECTION_LOGO_MOVIE_CAP]:
            images = maker_tmdb.fetch_json(f"/movie/{part['id']}/images",
                                           {"api_key": api_key, **lang_params}, "collection member logos",
                                           cache_ttl=maker_tmdb.DETAIL_TTL)
            title = str(part.get("title") or "").strip() or None
            out.extend(_build_tmdb_images(images.get("logos", []), origin=title))
        return out
    except maker_tmdb.TmdbUpstreamError:
        return []   # already logged by the fetch


@router.get("/tmdb/images", response_model=TmdbImagesResponse)
def tmdb_images(tmdb_id: int, media_type: str, language: str = "en", db: Session = Depends(get_db)) -> TmdbImagesResponse:
    """Fetch available posters, backdrops, and logos for a TMDB item. A person has only
    profile photos; they come back as posters."""
    import re

    mt = str(media_type or "").strip().lower()
    if mt not in (*TMDB_TYPES, "person"):
        raise HTTPException(status_code=400, detail="media_type must be movie, tv, collection, or person")

    # Validate language: ISO 639-1/2 code (2-3 lowercase alpha) or "all"
    lang = str(language or "en+textless").strip().lower()
    if lang not in ("all", "en+textless") and not re.fullmatch(r"[a-z]{2,3}", lang):
        lang = "en+textless"

    api_key = tmdb.saved_key(db)
    if not api_key:
        raise HTTPException(status_code=400, detail="TMDB API key not configured.")

    path = f"/{mt}/{tmdb_id}/images"
    params: dict[str, str] = {"api_key": api_key}
    img_lang = _build_lang_params(lang)
    if img_lang:
        params["include_image_language"] = img_lang

    # Galleries get reopened; artwork lists barely move minute to minute.
    data = _tmdb_get_json(path, params, "images", cache_ttl=maker_tmdb.DETAIL_TTL)

    if mt == "person":
        posters = _build_tmdb_images(data.get("profiles", []))
        posters.sort(key=lambda x: (0 if x.language is None else 1, -x.vote_average))
        return TmdbImagesResponse(posters=posters, backdrops=[], logos=[], season_posters=None)

    posters = _build_tmdb_images(data.get("posters", []))
    backdrops = _build_tmdb_images(data.get("backdrops", []), size_thumb="w780")
    logos = _build_tmdb_images(data.get("logos", []))
    # Collections have no logos of their own on TMDB; borrow the first member movie's, as the
    # artwork finder does.
    if mt == "collection":
        logos += _collection_member_logos(tmdb_id, api_key, img_lang)

    # Sort each group: textless (language=None) first, then by vote_average descending
    for group in (posters, backdrops, logos):
        group.sort(key=lambda x: (0 if x.language is None else 1, -x.vote_average))

    season_posters = _tmdb_season_poster_numbers(tmdb_id, api_key) if mt == "tv" else None
    return TmdbImagesResponse(posters=posters, backdrops=backdrops, logos=logos, season_posters=season_posters)


def _tmdb_season_poster_numbers(tmdb_id: int, api_key: str) -> list[int] | None:
    """Seasons TMDB holds a poster for, per the show record's per-season primary poster (any
    language; same cached call as tv-details). None when the record can't be read."""
    try:
        data = maker_tmdb.fetch_json(f"/tv/{tmdb_id}", {"api_key": api_key, "language": "en-US"},
                                     "TV details", cache_ttl=maker_tmdb.DETAIL_TTL)
    except maker_tmdb.TmdbUpstreamError:
        return None
    return sorted({int(s.get("season_number") or 0) for s in (data.get("seasons") or [])
                   if isinstance(s, dict) and s.get("poster_path")})


@router.get("/tmdb/image-proxy")
def tmdb_image_proxy(path: str, db: Session = Depends(get_db)):
    """Proxy a TMDB image download so the browser gets a proper filename."""
    from fastapi.responses import StreamingResponse

    if not path.startswith("/"):
        raise HTTPException(status_code=400, detail="Invalid image path")

    api_key = tmdb.saved_key(db)
    if not api_key:
        raise HTTPException(status_code=400, detail="TMDB API key not configured.")

    url = tmdb.image_url(path)
    try:
        resp = requests.get(url, stream=True, timeout=30)
    except Exception as exc:
        raise _tmdb_raise_http("image download", exc=exc)
    if resp.status_code != 200:
        raise _tmdb_raise_http("image download", status=resp.status_code)

    content_type = resp.headers.get("content-type", "image/jpeg")
    filename = path.lstrip("/")

    return StreamingResponse(
        resp.iter_content(chunk_size=8192),
        media_type=content_type,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


def _build_lang_params(lang: str) -> str | None:
    """Return the include_image_language value for TMDB, or None to omit it."""
    if lang == "all":
        return None
    if lang == "en+textless":
        return "en,null"
    return lang  # specific language, no textless


def _tvdb_season_list(tvdb_id: int, db: Session) -> list[TmdbSeasonInfo] | None:
    """Seasons from TheTVDB, or None when it's unconfigured, unusable, or has nothing to say.

    Sonarr takes its metadata from TVDB, so TVDB's season list is what a user's library actually
    reflects — TMDB's numbering and counts can disagree with it. This is an accuracy upgrade
    rather than a dependency, so every failure path returns None and lets TMDB stand.
    """
    if tvdb_id <= 0:
        return None
    api_key, pin = tvdb.get_tvdb_credentials(db)
    if not api_key:
        return None
    try:
        rows = tvdb.fetch_series_seasons(tvdb_id=tvdb_id, api_key=api_key, pin=pin)
    except tvdb.TvdbError as exc:
        log_warning(LogTags.API, f"TheTVDB season lookup failed for tvdb-{tvdb_id} ({exc}); using TMDB seasons")
        return None
    if not rows:
        return None
    return [
        TmdbSeasonInfo(
            season_number=r["number"],
            name=r["name"] or ("Specials" if r["number"] == 0 else f"Season {r['number']}"),
            # -1 marks "not determined" so an unknown is never mistaken for an empty season.
            episode_count=r.get("episode_count") if r.get("episode_count") is not None else -1,
            air_date=r["year"],       # TVDB gives a year only, not a full date
            poster_url=r["image"] or None,
            has_air_date=(r["dated_episode_count"] > 0)
            if isinstance(r.get("dated_episode_count"), int) else None,
        )
        for r in rows
    ]


class TmdbOverview(AnswerModel):
    overview: str = ""
    # Public CDN poster from the same details response
    poster_url: Optional[str] = None
    # ISO 639-1 code from the same details response (movies and TV; collections carry none)
    original_language: Optional[str] = None
    # TMDB's anime keyword, or Japanese animation when the keyword is missing
    anime: bool = False


_TMDB_ANIME_KEYWORD_ID = 210024   # TMDB has no anime genre; this keyword is the community's flag
_TMDB_ANIMATION_GENRE_ID = 16


def _tmdb_is_anime(data: dict[str, Any]) -> bool:
    """The anime keyword, else Animation plus a Japanese original language or origin country."""
    keywords = data.get("keywords") if isinstance(data.get("keywords"), dict) else {}
    entries = keywords.get("keywords") or keywords.get("results") or []   # movies vs TV
    for kw in entries:
        if not isinstance(kw, dict):
            continue
        if kw.get("id") == _TMDB_ANIME_KEYWORD_ID or str(kw.get("name") or "").strip().lower() == "anime":
            return True
    genre_ids = {g.get("id") for g in data.get("genres") or [] if isinstance(g, dict)}
    if _TMDB_ANIMATION_GENRE_ID not in genre_ids:
        return False
    countries = {str(c).upper() for c in data.get("origin_country") or []}
    countries |= {str(c.get("iso_3166_1") or "").upper() for c in data.get("production_countries") or [] if isinstance(c, dict)}
    return str(data.get("original_language") or "").strip().lower() == "ja" or "JP" in countries


@router.get("/tmdb/overview", response_model=TmdbOverview)
def tmdb_overview(tmdb_id: int, media_type: str, response: Response, db: Session = Depends(get_db)) -> TmdbOverview:
    """A title's description on its own.

    Unmatched detection builds its items from the *arr library, which carries ids and an *arr
    poster but no TMDB text, so those cards look it up on render rather than making every scan
    fetch a description for thousands of items.
    """
    mt = str(media_type or "").strip().lower()
    if mt not in (*TMDB_TYPES, "person"):
        raise HTTPException(status_code=400, detail="media_type must be movie, tv, collection, or person")

    api_key = tmdb.saved_key(db)
    if not api_key:
        raise HTTPException(status_code=400, detail="TMDB API key not configured.")

    # Keywords ride the same read (TMDB ignores the request on collections and people)
    data = _tmdb_get_json(f"/{mt}/{tmdb_id}",
                          {"api_key": api_key, "language": "en-US", "append_to_response": "keywords"}, "overview",
                          cache_ttl=maker_tmdb.OVERVIEW_TTL)
    response.headers["Cache-Control"] = "public, max-age=86400"
    # A person record has a biography and a profile photo instead of an overview and poster.
    poster_path = str(data.get("poster_path") or data.get("profile_path") or "").strip()
    return TmdbOverview(
        overview=str(data.get("overview") or data.get("biography") or ""),
        poster_url=tmdb.image_url(poster_path, "w185") if poster_path.startswith("/") else None,
        original_language=str(data.get("original_language") or "").strip().lower() or None,
        anime=_tmdb_is_anime(data),
    )


@router.get("/tv-details", response_model=TmdbTvDetails)
def tv_details(tmdb_id: int = 0, tvdb_id: int = 0, db: Session = Depends(get_db)) -> TmdbTvDetails:
    """TV show details for a maker card: the seasons list, season count, and series type.

    Seasons come from TheTVDB when a key is configured and the item has a tvdb_id, so the count
    matches Sonarr; otherwise they come from TMDB. The series type stays TMDB-only either way —
    TVDB has no Miniseries equivalent. A show TMDB doesn't carry — no tmdb_id, or one that isn't
    a TV entry (TheTVDB's remote id can point at a movie) — is served from TheTVDB alone.
    """
    if tmdb_id <= 0 and tvdb_id <= 0:
        raise HTTPException(status_code=400, detail="tmdb_id or tvdb_id is required.")

    data: dict[str, Any] = {}
    if tmdb_id > 0:
        api_key = tmdb.saved_key(db)
        if not api_key:
            raise HTTPException(status_code=400, detail="TMDB API key not configured.")
        path = f"/tv/{tmdb_id}"
        try:
            data = maker_tmdb.fetch_json(path, {"api_key": api_key, "language": "en-US"}, "TV details",
                                         cache_ttl=maker_tmdb.DETAIL_TTL)
        except maker_tmdb.TmdbUpstreamError as err:
            if err.status != 404 or tvdb_id <= 0:
                raise _tmdb_http_error(err)

    tmdb_seasons: list[TmdbSeasonInfo] = []
    for s in (data.get("seasons") or []):
        sn = int(s.get("season_number") or 0)
        poster_path = str(s.get("poster_path") or "")
        air_date = str(s.get("air_date") or "") or None
        tmdb_seasons.append(TmdbSeasonInfo(
            season_number=sn,
            name=str(s.get("name") or f"Season {sn}"),
            episode_count=int(s.get("episode_count") or 0),
            air_date=air_date,
            poster_url=tmdb.image_url(poster_path, "w185") if poster_path else None,
            has_air_date=air_date is not None,
        ))

    # TheTVDB lists a Specials season for every series whether or not it holds episodes (its own
    # site shows 0 for those). Each provider's list is judged by its OWN count: TheTVDB is
    # authoritative for shows — it carries specials TMDB doesn't list at all — so TMDB's view can't
    # decide what TheTVDB has. episode_count of -1 means "not determined", which keeps the season.
    def drop_empty_specials(rows: list[TmdbSeasonInfo]) -> list[TmdbSeasonInfo]:
        return [s for s in rows if s.season_number != 0 or s.episode_count != 0]

    tmdb_seasons = drop_empty_specials(tmdb_seasons)
    tvdb_seasons = drop_empty_specials(_tvdb_season_list(tvdb_id, db) or [])

    seasons = tmdb_seasons
    season_count = int(data.get("number_of_seasons") or 0)
    season_source = "tmdb"

    if tvdb_seasons:
        seasons = tvdb_seasons
        # Match TMDB's number_of_seasons semantics, which exclude specials.
        season_count = sum(1 for s in tvdb_seasons if s.season_number > 0)
        season_source = "tvdb"
    elif not data:
        raise HTTPException(status_code=404, detail="No TV entry found for this title on TMDB or TheTVDB.")

    return TmdbTvDetails(
        season_count=season_count,
        seasons=seasons,
        series_type=str(data.get("type") or "") or None,
        season_source=season_source,
        tmdb_found=bool(data),
        tmdb_seasons=tmdb_seasons,
        tvdb_seasons=tvdb_seasons,
    )


class TmdbAppleStorefront(AnswerModel):
    storefront: str           # Apple storefront id for the artwork-finder link
    iso: str                  # its country
    sold_in: list[str] = []   # countries whose Apple TV Store lists the title, preference-ordered


@router.get("/tmdb/apple-storefront", response_model=TmdbAppleStorefront)
def tmdb_apple_storefront(tmdb_id: int, media_type: str, db: Session = Depends(get_db)) -> TmdbAppleStorefront:
    """The Apple TV storefront to open for a title: English stores that list it first (TMDB watch
    providers, data sourced from JustWatch), then its country of origin, then the US."""
    mt = str(media_type or "").strip().lower()
    if mt in TMDB_LIBRARY_TYPES:
        api_key = tmdb.saved_key(db)
        if not api_key:
            raise HTTPException(status_code=400, detail="TMDB API key not configured.")
        try:
            origin, store = apple_tv.storefront_hints(tmdb_id, mt, api_key)
        except apple_tv.AppleTvError as exc:
            raise HTTPException(status_code=exc.status, detail=str(exc))
    else:
        origin, store = [], []
    plan = apple_tv.plan_storefronts(store, origin)
    return TmdbAppleStorefront(storefront=plan.storefront, iso=plan.iso, sold_in=plan.sold_in)


@router.get("/tmdb/season-images", response_model=TmdbImagesResponse)
def tmdb_season_images(tmdb_id: int, season_number: int, language: str = "en+textless", db: Session = Depends(get_db)) -> TmdbImagesResponse:
    """Fetch poster images for a specific TV season."""
    api_key = tmdb.saved_key(db)
    if not api_key:
        raise HTTPException(status_code=400, detail="TMDB API key not configured.")

    lang = str(language or "en+textless").strip().lower()
    if lang not in ("all", "en+textless") and not re.fullmatch(r"[a-z]{2,3}", lang):
        lang = "en+textless"

    path = f"/tv/{tmdb_id}/season/{season_number}/images"
    params: dict[str, str] = {"api_key": api_key}
    img_lang = _build_lang_params(lang)
    if img_lang:
        params["include_image_language"] = img_lang

    data = _tmdb_get_json(path, params, "season images", cache_ttl=maker_tmdb.DETAIL_TTL)

    posters = _build_tmdb_images(data.get("posters", []))
    posters.sort(key=lambda x: (0 if x.language is None else 1, -x.vote_average))

    return TmdbImagesResponse(posters=posters, backdrops=[], logos=[])


# ---------------------------------------------------------------------------
# TheTVDB image browser — a second source feeding the same gallery shape
# ---------------------------------------------------------------------------

def _tvdb_credentials(db: Session) -> tuple[str, str]:
    api_key, pin = tvdb.get_tvdb_credentials(db)
    if not api_key:
        raise HTTPException(status_code=400, detail="TheTVDB API key not configured.")
    return api_key, pin


def _tvdb_language(language: str) -> str:
    lang = str(language or "en+textless").strip().lower()
    if lang not in ("all", "en+textless") and not re.fullmatch(r"[a-z]{2,3}", lang):
        return "en+textless"
    return lang


def _tvdb_images_response(buckets: dict[str, list[dict]]) -> TmdbImagesResponse:
    return TmdbImagesResponse(
        posters=[TmdbImage(**i) for i in buckets["posters"]],
        backdrops=[TmdbImage(**i) for i in buckets["backdrops"]],
        logos=[TmdbImage(**i) for i in buckets["logos"]],
    )


@router.get("/tvdb/images", response_model=TmdbImagesResponse)
def tvdb_images(media_type: str, tvdb_id: int = 0, imdb_id: str = "", language: str = "en+textless",
                db: Session = Depends(get_db)) -> TmdbImagesResponse:
    """Posters, backgrounds, and logos for a title from TheTVDB.

    Returns empty lists (not an error) when the title simply has no TVDB entry — collections
    have none at all, and plenty of movies aren't in TVDB.
    """
    mt = str(media_type or "").strip().lower()
    if mt not in TMDB_TYPES:
        raise HTTPException(status_code=400, detail="media_type must be movie, tv, or collection")

    empty = TmdbImagesResponse(posters=[], backdrops=[], logos=[], season_posters=[] if mt == "tv" else None)
    if mt == "collection":
        return empty  # TVDB has no collection entity

    api_key, pin = _tvdb_credentials(db)
    try:
        resolved = tvdb.resolve_tvdb_id(media_type=mt, tvdb_id=tvdb_id,
                                        imdb_id=str(imdb_id or "").strip(), api_key=api_key, pin=pin)
        if not resolved:
            return empty
        records = tvdb.fetch_artwork(tvdb_id=resolved, media_type=mt, api_key=api_key, pin=pin)
        types = tvdb.artwork_types(api_key, pin)
        buckets = tvdb.group_artwork(records, types, _tvdb_language(language))
    except tvdb.TvdbError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc))

    response = _tvdb_images_response(buckets)
    if mt == "tv":
        try:
            numbers = tvdb.fetch_season_numbers(tvdb_id=resolved, api_key=api_key, pin=pin)
            response.season_posters = tvdb.season_poster_numbers(records, types, _tvdb_language(language), numbers)
        except tvdb.TvdbError:
            pass  # the gallery itself loaded; the season hint stays unknown
    return response


@router.get("/tvdb/season-images", response_model=TmdbImagesResponse)
def tvdb_season_images(tvdb_id: int, season_number: int, language: str = "en+textless",
                       db: Session = Depends(get_db)) -> TmdbImagesResponse:
    """Poster images for one TV season from TheTVDB."""
    api_key, pin = _tvdb_credentials(db)
    if tvdb_id <= 0:
        return TmdbImagesResponse(posters=[], backdrops=[], logos=[])
    try:
        records = tvdb.fetch_season_artwork(
            tvdb_id=tvdb_id, season_number=season_number, api_key=api_key, pin=pin,
        )
        # Already scoped to one season, so the season-artwork filter must not apply here.
        buckets = tvdb.group_artwork(records, tvdb.artwork_types(api_key, pin),
                                     _tvdb_language(language), title_only=False)
    except tvdb.TvdbError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc))

    # Season artwork is posters as far as the gallery is concerned.
    return TmdbImagesResponse(posters=[TmdbImage(**i) for i in buckets["posters"]], backdrops=[], logos=[])


# ------------------------------------------------------------------ fanart.tv image browser

def _fanart_key(db: Session) -> str:
    key = fanart.get_fanart_key(db)
    if not key:
        raise HTTPException(status_code=400, detail="fanart.tv API key not configured.")
    return key


def _fanart_image(entry: dict) -> TmdbImage:
    return TmdbImage(file_path=entry["file_path"], width=entry["width"], height=entry["height"],
                     language=entry["language"], vote_average=entry["vote_average"],
                     url_thumb=entry["url_thumb"], url_full=entry["url_full"])


@router.get("/fanart/images", response_model=TmdbImagesResponse)
def fanart_images(media_type: str, tmdb_id: int = 0, tvdb_id: int = 0, imdb_id: str = "",
                  language: str = "en+textless", db: Session = Depends(get_db)) -> TmdbImagesResponse:
    """Posters, backgrounds, and logos for a title from fanart.tv — movies by TMDB (else IMDb)
    id, series by TheTVDB id.

    Returns empty lists (not an error) when the title has no usable id or no fanart.tv entry —
    collections have none at all.
    """
    mt = str(media_type or "").strip().lower()
    if mt not in TMDB_TYPES:
        raise HTTPException(status_code=400, detail="media_type must be movie, tv, or collection")

    empty = TmdbImagesResponse(posters=[], backdrops=[], logos=[], season_posters=[] if mt == "tv" else None)
    if mt == "collection":
        return empty  # fanart.tv has no collection entity

    key = _fanart_key(db)
    try:
        record = fanart.fetch_artwork(media_type=mt, tmdb_id=tmdb_id or None,
                                      imdb_id=str(imdb_id or "").strip() or None,
                                      tvdb_id=tvdb_id or None, api_key=key)
    except fanart.FanartError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc))
    wanted = fanart.wanted_languages(_tvdb_language(language))
    buckets = fanart.group_artwork(record, mt, wanted)
    return TmdbImagesResponse(
        posters=[_fanart_image(i) for i in buckets["posters"]],
        backdrops=[_fanart_image(i) for i in buckets["backgrounds"]],
        logos=[_fanart_image(i) for i in buckets["logos"]],
        season_posters=fanart.season_poster_numbers(record, wanted) if mt == "tv" else None,
    )


@router.get("/fanart/season-images", response_model=TmdbImagesResponse)
def fanart_season_images(tvdb_id: int, season_number: int, language: str = "en+textless",
                         db: Session = Depends(get_db)) -> TmdbImagesResponse:
    """Poster images for one TV season from fanart.tv (keyed by TheTVDB id, like its series art)."""
    key = _fanart_key(db)
    if tvdb_id <= 0:
        return TmdbImagesResponse(posters=[], backdrops=[], logos=[])
    try:
        record = fanart.fetch_artwork(media_type="tv", tmdb_id=None, imdb_id=None, tvdb_id=tvdb_id, api_key=key)
    except fanart.FanartError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc))
    posters = fanart.season_posters(record, season_number, fanart.wanted_languages(_tvdb_language(language)))
    return TmdbImagesResponse(posters=[_fanart_image(i) for i in posters], backdrops=[], logos=[])


# ------------------------------------------------------------------ Apple TV image browser

def _apple_plan(db: Session, media_type: str, tmdb_id: int) -> apple_tv.StorefrontPlan:
    """Storefronts to search, from TMDB's watch providers when a TMDB id and key are at hand."""
    origin, store = apple_tv.storefront_hints(tmdb_id or None, media_type, tmdb.saved_key(db))
    return apple_tv.plan_storefronts(store, origin)


def _apple_find(db: Session, media_type: str, title: str, year: int, tmdb_id: int) -> Optional[apple_tv.Found]:
    if not apple_tv.is_enabled(db):
        raise HTTPException(status_code=400, detail="Apple TV artwork is turned off in Settings → General → API Keys.")
    try:
        plan = _apple_plan(db, media_type, tmdb_id)
        return apple_tv.fetch_artwork(media_type=media_type, title=title, year=year or None, plan=plan)
    except apple_tv.AppleTvError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc))


@router.get("/apple/images", response_model=TmdbImagesResponse)
def apple_images(media_type: str, title: str, year: int = 0, tmdb_id: int = 0, language: str = "en+textless",
                 db: Session = Depends(get_db)) -> TmdbImagesResponse:
    """Posters, backgrounds, and logos for a title from Apple TV, found by name in the storefronts
    that sell it. A show's cover art is square and is listed with the posters.

    Returns empty lists (not an error) when no storefront lists the title — collections have no
    Apple TV entity at all.
    """
    mt = str(media_type or "").strip().lower()
    if mt not in TMDB_TYPES:
        raise HTTPException(status_code=400, detail="media_type must be movie, tv, or collection")

    empty = TmdbImagesResponse(posters=[], backdrops=[], logos=[], season_posters=[] if mt == "tv" else None)
    if mt == "collection":
        return empty

    found = _apple_find(db, mt, title, year, tmdb_id)
    if not found:
        return empty
    wanted = fanart.wanted_languages(_tvdb_language(language))
    try:
        buckets = apple_tv.artwork_for(found, _tvdb_language(language), wanted)
    except apple_tv.AppleTvError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc))
    response = TmdbImagesResponse(
        posters=[_fanart_image(i) for i in buckets["posters"] + buckets["squareart"]],
        backdrops=[_fanart_image(i) for i in buckets["backgrounds"]],
        logos=[_fanart_image(i) for i in buckets["logos"]],
    )
    if mt == "tv":
        try:
            seasons = apple_tv.fetch_seasons(str(found.item.get("id") or ""), found.storefront)
            response.season_posters = apple_tv.season_poster_numbers(seasons, wanted, apple_tv.storefront_language(found.iso))
        except apple_tv.AppleTvError:
            pass  # the show's own art loaded; the season hint stays unknown
    return response


@router.get("/apple/season-images", response_model=TmdbImagesResponse)
def apple_season_images(title: str, season_number: int, year: int = 0, tmdb_id: int = 0,
                        language: str = "en+textless", db: Session = Depends(get_db)) -> TmdbImagesResponse:
    """One season's cover art from Apple TV (a square, like the show's)."""
    empty = TmdbImagesResponse(posters=[], backdrops=[], logos=[])
    found = _apple_find(db, "tv", title, year, tmdb_id)
    if not found:
        return empty
    try:
        seasons = apple_tv.fetch_seasons(str(found.item.get("id") or ""), found.storefront)
    except apple_tv.AppleTvError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc))
    posters = apple_tv.season_posters(seasons, season_number, fanart.wanted_languages(_tvdb_language(language)),
                                      apple_tv.storefront_language(found.iso))
    return TmdbImagesResponse(posters=[_fanart_image(i) for i in posters], backdrops=[], logos=[])


@router.get("/tvdb/image-proxy")
def tvdb_image_proxy(url: str):
    """Proxy a TVDB artwork download so the browser gets a proper filename."""
    from fastapi.responses import StreamingResponse

    if not tvdb.is_tvdb_image_url(url):
        raise HTTPException(status_code=400, detail="Invalid image URL")

    try:
        resp = requests.get(url, stream=True, timeout=30)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Failed to download image from TheTVDB: {exc}")
    if resp.status_code != 200:
        raise HTTPException(status_code=502, detail=f"TheTVDB image download failed (HTTP {resp.status_code}).")

    filename = url.rstrip("/").split("/")[-1] or "artwork.jpg"
    return StreamingResponse(
        resp.iter_content(chunk_size=8192),
        media_type=resp.headers.get("content-type", "image/jpeg"),
        headers={"Content-Disposition": _content_disposition("attachment", filename)},
    )
