"""The maker tools' poster check: which of a page's titles already have a poster on a synced drive, in which styles and seasons."""
import re

from fastapi import APIRouter, Depends
from pydantic import BaseModel, field_validator
from sqlalchemy import or_
from sqlalchemy.orm import Session

from database import get_db
from models.drive import Drive
from util.constants import illegal_chars_regex
from util.data.extract import TMDB_TAG_RE, TVDB_TAG_RE
from util.poster_styles import drive_style

router = APIRouter(prefix="/api/maker-tools", tags=["maker-tools"])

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
    @field_validator("tmdb_id", "tvdb_id", mode="before", json_schema_input_type=int | None)
    @classmethod
    def _null_id_is_none(cls, v):
        return 0 if v is None else v


class PosterCheckRequest(BaseModel):
    items: list[PosterCheckItem]


class PosterStyleEntry(BaseModel):
    style: str          # the drive's style; a user's own drive is Custom
    seasons: list[int]  # the seasons found, lowest first; none for a movie or a collection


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


def _names_to_look_for(title: str) -> list[str]:
    """How a file may be named for a title: as written, and without the signs not every drive can hold."""
    as_written = " ".join(title.split())
    without_signs = " ".join(illegal_chars_regex.sub("", title).split())
    return [name for name in dict.fromkeys((as_written, without_signs)) if name]


@router.post("/tmdb/poster-check")
def tmdb_poster_check(
    payload: PosterCheckRequest,
    db: Session = Depends(get_db),
) -> dict[str, list[PosterStyleEntry]]:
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

    result: dict[str, list[PosterStyleEntry]] = {}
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
                PosterStyleEntry(style=style, seasons=sorted(style_seasons[style]))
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
    unmatched: list[tuple[str, PosterCheckItem, list[str]]] = []
    for key, item in items:
        style_seasons = _collect_style_seasons(rows_by_id.get(item.tmdb_id, []), item.media_type, item.year)
        if style_seasons:
            _emit(key, style_seasons)
            continue
        unmatched.append((key, item, _names_to_look_for(item.title)))

    if unmatched:
        clauses = []
        for _, item, names in unmatched:
            for name in names:
                # A backslash, a percent sign or an underscore in a title stands for itself
                exact = name.replace("\\", "\\\\").replace("%", r"\%").replace("_", r"\_")
                clauses.append(Poster.file_name.ilike(exact + " (%", escape="\\"))
            if item.tvdb_id > 0:
                clauses.append(Poster.file_name.ilike(f"%{{tvdb-{item.tvdb_id}}}%"))
        fallback_rows = (
            db.query(Poster, Drive)
            .join(Drive, Poster.drive_id == Drive.drive_id)
            .filter(or_(*clauses), Drive.last_synced.isnot(None))
            .all()
        )
        for key, item, names in unmatched:
            prefixes = tuple(f"{name} (".lower() for name in names)
            tag = f"{{tvdb-{item.tvdb_id}}}" if item.tvdb_id > 0 else None
            item_rows = [
                (p, d) for (p, d) in fallback_rows
                if p.file_name.lower().startswith(prefixes)
                or (tag and tag in p.file_name.lower())
            ]
            _emit(key, _collect_style_seasons(item_rows, item.media_type, item.year,
                                              expected_tmdb_id=item.tmdb_id or None,
                                              expected_tvdb_id=item.tvdb_id or None))

    return result
