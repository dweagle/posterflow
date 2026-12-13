"""The request upload picker's rule: the finished exports on the server, which poster each one is, and which of them
a request asks for."""
import os
import re
from pathlib import Path

from sqlalchemy.orm import Session

from core.logging import LogTags, log_warning
from models.setting import get_setting_value
from util.constants import year_regex
from util.data.extract import extract_ids
from util.data.normalization import normalize_titles
from util.image_types import IMAGE_EXTENSIONS

# The folders the picker lists: where the editor panels save finished posters.
SETTING_POSTER_EXPORT_FOLDER = "poster_export_folder"             # panel Poster button JPGs (selected poster layer)
SETTING_PSD_IMAGE_EXPORT_FOLDER = "psd_image_export_folder"       # CL2K image export folder
SETTING_PSD_IMAGE_EXPORT_FOLDER_MM2K = "psd_image_export_folder_mm2k"

_EXPORT_PICKER_SOURCES = (
    ("poster", SETTING_POSTER_EXPORT_FOLDER),
    ("cl2k", SETTING_PSD_IMAGE_EXPORT_FOLDER),
    ("mm2k", SETTING_PSD_IMAGE_EXPORT_FOLDER_MM2K),
)
_EXPORT_PICKER_EXTS = IMAGE_EXTENSIONS
_EXPORT_PICKER_CAP = 400
# " - Season N" / " - Specials" from the panels' Poster button, then Photopea's " (k)" duplicate suffix.
_EXPORT_SEASON_RE = re.compile(r" - (?:Season (\d+)|(Specials))(?: \(\d{1,3}\))?$", re.IGNORECASE)
_EXPORT_TAIL_RE = re.compile(r"(?: - (?:Season \d+|Specials))?(?: \(\d{1,3}\))?$", re.IGNORECASE)
_EXPORT_COLLECTION_RE = re.compile(r" - Collection(?: \(\d{1,3}\))?$", re.IGNORECASE)
_EXPORT_COLLECTION = "collection"   # the slot of a collection poster exported beside another title's own


def _export_picker_roots(db: Session) -> list[tuple[str, Path]]:
    """(source, folder) for each configured export folder, duplicates dropped."""
    roots: list[tuple[str, Path]] = []
    seen: set[Path] = set()
    for source, key in _EXPORT_PICKER_SOURCES:
        raw = (get_setting_value(db, key) or "").strip()
        if not raw:
            continue
        folder = Path(raw)
        resolved = folder.resolve()
        if resolved in seen:
            continue
        seen.add(resolved)
        roots.append((source, folder))
    return roots


def _export_season(stem: str) -> int | None:
    """Season number from the export suffix; 0 = Specials, None = plain poster."""
    m = _EXPORT_SEASON_RE.search(stem)
    if not m:
        return None
    return 0 if m.group(2) else int(m.group(1))


def _export_is_collection(stem: str) -> bool:
    """A collection poster exported from a movie or show PSD: it carries that title's ids and ends " - Collection"."""
    return _EXPORT_COLLECTION_RE.search(stem) is not None


def _export_looks_like_person(stem: str) -> bool:
    """A person export is "Name {tmdb-N}": no year, no tvdb/imdb tag, no season suffix. Movie and
    TV exports always carry a year (and usually an imdb/tvdb tag)."""
    lower = stem.lower()
    return (year_regex.search(stem) is None and "{tvdb-" not in lower and "{imdb-" not in lower
            and _export_season(stem) is None)


def _export_match(stem: str, *, tmdb_id: int | None, tvdb_id: int | None, title: str,
                  year: int | None, seasons: set[int], media_type: str = "") -> str | None:
    """'exact' when the file is the requested item in a requested slot (one of `seasons`, or the
    plain poster when none), 'item' when it is the same title in another slot, None otherwise.
    Id tags decide; untagged files fall back to title + year. TMDB ids are per namespace, so a
    person request only id-matches a person-looking file and a movie/show request never does.
    A " - Collection" export is the plain poster only for a collection request; for the movie or
    show it was exported from it is 'item'."""
    file_tmdb, file_tvdb, _ = extract_ids(stem)
    if file_tmdb or file_tvdb:
        same = ((tmdb_id is not None and file_tmdb == tmdb_id)
                or (tvdb_id is not None and file_tvdb == tvdb_id))
        if same and media_type == "person":
            same = _export_looks_like_person(stem)
        elif same and media_type in ("movie", "show", "season"):
            same = not _export_looks_like_person(stem)
    else:
        want = normalize_titles(title or "")
        same = bool(want) and normalize_titles(_EXPORT_TAIL_RE.sub("", stem)) == want
        if same and year:
            m = year_regex.search(stem)
            same = m is None or int(m.group(1)) == year
    if not same:
        return None
    if media_type != "collection" and _export_is_collection(stem):
        return "item"
    file_season = _export_season(stem)
    wanted = file_season in seasons if seasons else file_season is None
    return "exact" if wanted else "item"


def _list_export_files(root: Path, source: str) -> list[dict]:
    """Flat scan of one export folder; hidden entries and non-images skipped."""
    files: list[dict] = []
    try:
        with os.scandir(root) as it:
            for entry in it:
                if entry.name.startswith(".") or not entry.name.lower().endswith(_EXPORT_PICKER_EXTS):
                    continue
                try:
                    if not entry.is_file():
                        continue
                    st = entry.stat()
                except OSError:
                    continue
                files.append({"name": entry.name, "source": source, "size": st.st_size, "mtime": st.st_mtime})
    except OSError as exc:
        log_warning(LogTags.API, f"Export picker could not read {root}: {exc}")
    return files


# Which posters a request asks for, and which exports are picked for it. The one copy of this rule:
# the upload picker shows it, and the editor panels' Upload button posts by it (api/community_maker.py).

def _export_slot(stem: str, media_type: str = "") -> int | str | None:
    """Which poster an export is: None the plain poster, N a season (0 = Specials), "collection" a
    collection poster exported beside another title's own. For a collection request that one is the plain poster."""
    if _export_is_collection(stem):
        return None if media_type == "collection" else _EXPORT_COLLECTION
    return _export_season(stem)


def _export_requested_slots(media_type: str, season_number: int | None, notes: str | None) -> list | None:
    """The slots a request asks for, in request order; None = every poster of the show. A multi-season
    request names its seasons on the first notes line ("Seasons: 1, 2")."""
    if media_type == "show":
        return None
    if media_type != "season":
        return [None]
    if season_number is not None:
        return [int(season_number)]
    first = str(notes or "").split("\n")[0]
    if not first.startswith("Seasons: "):
        return None
    numbers = [re.match(r"[+-]?\d+", part.strip()) for part in first[len("Seasons: "):].split(",")]
    return [int(m.group()) for m in numbers if m] or None


def _export_slot_requested(slot: int | str | None, slots: list | None) -> bool:
    """Whether the request asks for a slot. No request asks for another title's collection poster."""
    return slot != _EXPORT_COLLECTION if slots is None else slot in slots


def list_request_exports(db: Session, *, tmdb_id: int | None, tvdb_id: int | None, title: str, year: int | None,
                         media_type: str, season_number: int | None, notes: str | None) -> dict:
    """Finished exports on the server, seen from one request: every configured export folder, newest
    first. Each file says how it relates to the request: `match` ('exact', 'item' = same title in
    another slot, None), `season`, `collection`, `requested`, and `selected` for the newest export of
    each requested poster. `seasons` lists the requested season numbers (0 = Specials). The request's
    type keeps an id match inside its TMDB namespace. Blocking FS work."""
    mt = str(media_type or "").strip().lower()
    slots = _export_requested_slots(mt, season_number, notes)
    seasons = [s for s in (slots or []) if isinstance(s, int)]
    folders: list[dict] = []
    files: list[dict] = []
    for source, folder in _export_picker_roots(db):
        exists = folder.is_dir()
        folders.append({"source": source, "folder": str(folder), "exists": exists})
        if exists:
            files.extend(_list_export_files(folder, source))
    files.sort(key=lambda f: f["mtime"], reverse=True)
    truncated = len(files) > _EXPORT_PICKER_CAP
    files = files[:_EXPORT_PICKER_CAP]
    newest: dict = {}
    for f in files:
        stem = Path(f["name"]).stem
        slot = _export_slot(stem, mt)
        f["season"] = _export_season(stem)
        f["collection"] = slot == _EXPORT_COLLECTION
        f["match"] = _export_match(stem, tmdb_id=tmdb_id, tvdb_id=tvdb_id, title=title, year=year,
                                   seasons=set(seasons), media_type=mt)
        f["requested"] = f["match"] is not None and _export_slot_requested(slot, slots)
        f["selected"] = f["requested"] and slot not in newest
        if f["match"] is not None:
            newest.setdefault(slot, f)
    return {"folders": folders, "files": files, "truncated": truncated, "seasons": seasons}
