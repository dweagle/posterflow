import json
import logging
import re
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, Iterator, List, Optional, Set, Tuple
from urllib.parse import quote

import requests

from util.image_types import IMAGE_CONTENT_TYPES
from util.media_server.client import MediaServerClient
from util.media_server.types import (
    IMAGE_KIND_BACKGROUND,
    IMAGE_KIND_CARD,
    IMAGE_KIND_LOGO,
    IMAGE_KIND_POSTER,
    SERVER_CAPABILITIES,
    MediaServerInfo,
    MediaServerItem,
    MediaServerLibrary,
    provider_ids_match,
)
from util.id_providers import ID_FIELDS, ID_PROVIDERS
from util.media_types import LIBRARY_TYPES, SHOW_PART_TYPES, TITLE_TYPES

logging.getLogger("requests").setLevel(logging.WARNING)

# Tofa artwork type per image kind; squareart has no Tofa equivalent
IMAGE_TYPE_MAP = {
    IMAGE_KIND_POSTER: "poster",
    IMAGE_KIND_LOGO: "logo",
    IMAGE_KIND_BACKGROUND: "backdrop",
}

# The title field an uploaded or chosen image locks, which is also where the image's path sits
IMAGE_FIELDS = {
    IMAGE_KIND_POSTER: "poster_path",
    IMAGE_KIND_LOGO: "logo_path",
    IMAGE_KIND_BACKGROUND: "backdrop_path",
}

KIND_MAP = {"movie": "movie", "tv": "show"}  # library kinds and title types alike

MEDIA_TYPE_PARAMS = {
    "movie": "movie",
    "movies": "movie",
    "show": "tv",
    "shows": "tv",
}
COLLECTION_TYPES = ("collection", "collections")

CONTENT_TYPES = IMAGE_CONTENT_TYPES
FIELD_KEYS = {"genre": "genres", "studio": "studios"}

PAGE_SIZE = 200  # the most a title listing gives per page
BATCH_SIZE = 50  # the most ids one batch request takes
DETAILS_AGE = 900  # seconds a library's kept read is listed from; an older one is read whole again
FILES_PAGE = 1000
REFRESH_POLLS = 60  # half-second looks at a title's refresh before moving on without it
COLLECTIONS_KEY = "collections"
# What is read of a title's record. A library's records are cut down to this as they arrive: whole, one show's is hundreds of KB.
TITLE_KEYS = ("id", "library_id", "media_type", "title", "original_title", "release_date", "scan_year_hint", "added_at", "provider_ids", *ID_FIELDS,
              "poster_path", "content_rating", "tofa_audience_rating", "tofa_critics_rating", "genres", "studios")
SEASON_KEYS = ("id", "season_number", "title", "air_date", "poster_path")
EPISODE_KEYS = ("id", "episode_number", "title", "air_date", "still_path", "tmdb_episode_id")
FILE_KEYS = ("file_path", "available", "resolution", "height", "active_width", "active_height", "hdr", "dolby_vision_profile", "video_codec",
             "display_aspect_ratio", "duration_ms", "bitrate")
AUDIO_KEYS = ("language", "codec", "profile", "atmos", "title", "channels")
SUBTITLE_KEYS = ("language",)
SHOW_FILE_KEYS = ("file_path", "available")  # a show's own file list repeats its episodes' files: only its folder is read from it
FRAME_SOURCE = "generated"  # the source of a still Tofa cut from the video
FRAME_NAME = "generated-"  # what such a still's file name starts with
_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.IGNORECASE)  # a title, season or episode id


def _year(value: Any) -> Optional[int]:
    try:
        return int(str(value)[:4])
    except (TypeError, ValueError):
        return None


def _number(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _provider_ids(detail: Dict[str, Any]) -> Dict[str, str]:
    """tmdb/tvdb/imdb ids of a title; Tofa's own `tofa-connect` entry is left out."""
    out: Dict[str, str] = {}
    for row in detail.get("provider_ids") or []:
        name = str(row.get("provider") or "").strip().lower() if isinstance(row, dict) else ""
        value = str(row.get("provider_id") or "").strip() if isinstance(row, dict) else ""
        if name in ID_PROVIDERS and value:
            out[name] = value
    for name in ID_PROVIDERS:
        value = detail.get(f"{name}_id")
        if name not in out and value not in (None, ""):
            out[name] = str(value).strip()
    return out


def _ratings(detail: Dict[str, Any]) -> Dict[str, float]:
    """The audience and critics scores Tofa shows for a title, on a 0-10 scale (it holds them
    as 0-100; its `rating` field is a popularity figure, not a score)."""
    out: Dict[str, float] = {}
    for key, field in (("audience", "tofa_audience_rating"), ("critic", "tofa_critics_rating")):
        try:
            if detail.get(field) is not None:
                out[key] = float(detail[field]) / 10.0
        except (TypeError, ValueError):
            pass
    return out


def _image_tag(path: Any) -> str:
    """The tag of an image for the listings: its path, which is new with every upload."""
    return f"tofa:{path}" if path else ""


def _has_file(episode: Dict[str, Any]) -> bool:
    return any(isinstance(f, dict) and f.get("available", True) for f in episode.get("files") or [])


def _kept(row: Dict[str, Any], keys: Tuple[str, ...]) -> Dict[str, Any]:
    return {key: row[key] for key in keys if key in row}


def _dicts(rows: Any) -> List[Dict[str, Any]]:
    return [row for row in rows or [] if isinstance(row, dict)]


def _cut_file(row: Dict[str, Any]) -> Dict[str, Any]:
    return {
        **_kept(row, FILE_KEYS),
        "audio_tracks": [_kept(track, AUDIO_KEYS) for track in _dicts(row.get("audio_tracks"))],
        "subtitle_tracks": [_kept(track, SUBTITLE_KEYS) for track in _dicts(row.get("subtitle_tracks"))],
    }


def _cut_title(row: Dict[str, Any]) -> Dict[str, Any]:
    """A title's record with only what is read of it."""
    files = _dicts(row.get("files"))
    return {
        **_kept(row, TITLE_KEYS),
        "files": [_kept(f, SHOW_FILE_KEYS) for f in files] if row.get("media_type") == "tv" else [_cut_file(f) for f in files],
        "seasons": [
            {**_kept(season, SEASON_KEYS), "episodes": [
                {**_kept(episode, EPISODE_KEYS), "files": [_cut_file(f) for f in _dicts(episode.get("files"))]}
                for episode in _dicts(season.get("episodes"))
            ]}
            for season in _dicts(row.get("seasons"))
        ],
    }


class TofaClient(MediaServerClient):
    """Tofa REST client (0.14+, API 201; written from its published OpenAPI document)."""

    server_type = "tofa"
    capabilities = SERVER_CAPABILITIES[server_type]

    def __init__(self, url: str, api_key: str, logger: Any = None, app_version: str = "") -> None:
        super().__init__()
        self.logger = logger
        self.max_retries = 3
        self.timeout = 30
        self.url = url.rstrip("/")
        self.api_key = api_key
        self.session = requests.Session()
        self.session.headers.update(
            {
                "Accept": "application/json",
                "Authorization": f"Bearer {api_key}",
                "User-Agent": f"Posterflow/{app_version or 'unknown'}",
            }
        )

        self._libraries_cache: Optional[List[MediaServerLibrary]] = None
        self._libraries_unanswered = False  # the last library list request got no answer
        # per library: when it was read, and its titles by id as JSON text (far smaller than as records)
        self._details_cache: Dict[str, Tuple[float, Dict[str, str]]] = {}
        self._details_lock = threading.Lock()  # one listing at a time: a second one lists from the first one's read
        self._changed: Set[str] = set()  # titles this client changed since their record was read
        self._changed_guard = threading.Lock()
        self._title_locks: Dict[str, threading.RLock] = {}
        self._locks_guard = threading.Lock()
        self.failed_requests = 0  # requests given up on; a listing then comes back empty, which is no answer

        info = self.get_server_info()
        if not info:
            return
        self.server_id = info.server_id
        self.server_name = info.name
        self.server_version = info.version
        self.connect_status = True

    def _request(
        self,
        method: str,
        path: str,
        params: Optional[Dict[str, Any]] = None,
        json: Any = None,
        files: Any = None,
        missing_ok: bool = False,
    ) -> Optional[Any]:
        """The answer's JSON (True for an empty one), None when the server gave none. With
        `missing_ok` a 404 is an answer too: None, without retries."""
        endpoint = f"{self.url}{path}"
        for i in range(self.max_retries):
            try:
                response = self.session.request(
                    method, endpoint, params=params, json=json, files=files, timeout=self.timeout
                )
                if missing_ok and response.status_code == 404:
                    return None
                response.raise_for_status()
                if response.status_code == 204 or not response.content:
                    return True
                return response.json()
            except requests.exceptions.RequestException as ex:
                if i < self.max_retries - 1:
                    if self.logger:
                        self.logger.warning(
                            f"Tofa {method} {path} failed ({ex}), retrying ({i + 1}/{self.max_retries})..."
                        )
                    time.sleep(1)
                else:
                    if self.logger:
                        self.logger.error(f"Tofa {method} {path} failed after {self.max_retries} retries: {ex}")
        self.failed_requests += 1
        return None

    def get_server_info(self) -> Optional[MediaServerInfo]:
        data = self._request("GET", "/api/v1/system/info")
        if not isinstance(data, dict):
            return None
        # Tofa has no server name of its own: the instance name the user gave stands in
        return MediaServerInfo(
            server_id=str(data.get("server_id") or ""),
            name="Tofa",
            version=str(data.get("version") or ""),
        )

    def get_libraries(self) -> List[MediaServerLibrary]:
        if self._libraries_cache is not None:
            return self._libraries_cache
        data = self._request("GET", "/api/v1/libraries", params={"all": "true"})
        self._libraries_unanswered = data is None
        libraries: List[MediaServerLibrary] = []
        for row in data if isinstance(data, list) else []:
            kind = str(row.get("library_kind") or row.get("media_type") or "").lower()
            paths = row.get("paths") or ([row["path"]] if row.get("path") else [])
            libraries.append(
                MediaServerLibrary(
                    key=str(row.get("id") or ""),
                    title=str(row.get("name") or ""),
                    type=KIND_MAP.get(kind, kind),
                    locations=[str(p) for p in paths],
                    language=str((row.get("settings") or {}).get("language") or ""),
                )
            )
        if libraries:
            self._libraries_cache = libraries
        return libraries

    def require_libraries(self) -> List[MediaServerLibrary]:
        libraries = self.get_libraries()
        if self._libraries_unanswered:
            raise ConnectionError("no answer to the library list request")
        return libraries

    def _library(self, local_id: Optional[str]) -> Optional[MediaServerLibrary]:
        return next((l for l in self.get_libraries() if l.key == local_id), None) if local_id else None

    def _library_selected(self, library: MediaServerLibrary, library_keys: List[str]) -> bool:
        """Whether a caller's library_keys selection names this library (global or local key)."""
        return self.global_library_key(library.key) in library_keys or library.key in library_keys

    def _summaries(self, params: Dict[str, Any], limit: Optional[int] = None) -> List[Dict[str, Any]]:
        """Every row of a title listing, page by page (rows carry the title's id and TMDB id only)."""
        rows: List[Dict[str, Any]] = []
        page = 1
        while True:
            data = self._request("GET", "/api/v1/media", params={**params, "page": page, "per_page": min(PAGE_SIZE, limit or PAGE_SIZE)})
            if not isinstance(data, dict):
                break
            batch = [row for row in data.get("items") or [] if isinstance(row, dict)]
            rows.extend(batch)
            total_pages = data.get("total_pages")
            if not batch or (limit and len(rows) >= limit) or (isinstance(total_pages, int) and page >= total_pages):
                break
            page += 1
        return rows[:limit] if limit else rows

    def _read_details(self, ids: List[str], on_page: Optional[Callable[[int], None]] = None) -> Iterator[Dict[str, Any]]:
        """Each title's record, cut down to what is read of it (ids, files, seasons and their
        episodes), in the order asked. One batch is in memory at a time."""
        for start in range(0, len(ids), BATCH_SIZE):
            chunk = ids[start:start + BATCH_SIZE]
            data = self._request("POST", "/api/v1/media/batch", json={"ids": chunk})
            found = {str(row["id"]): _cut_title(row) for row in _dicts(data if isinstance(data, list) else []) if row.get("id")}
            del data  # the whole records go before the next batch is read
            yield from (found[i] for i in chunk if i in found)
            if on_page and start + BATCH_SIZE < len(ids):
                on_page(start + len(chunk))

    def _details(self, ids: List[str], on_page: Optional[Callable[[int], None]] = None) -> List[Dict[str, Any]]:
        return list(self._read_details(ids, on_page))

    def _changed_title(self, title_id: str) -> None:
        """This client changed a title, a season or an episode of it: its record is read again before the next listing."""
        with self._changed_guard:
            self._changed.add(str(title_id))

    def _take_changed(self, ids: Iterable[str]) -> List[str]:
        """The changed titles among these, no longer marked: a change that lands while they are read marks them again."""
        with self._changed_guard:
            taken = [i for i in ids if i in self._changed] if self._changed else []
            self._changed.difference_update(taken)
        return taken

    def _texts(self, ids: List[str], on_page: Optional[Callable[[int], None]] = None) -> Dict[str, str]:
        return {str(detail["id"]): json.dumps(detail, separators=(",", ":")) for detail in self._read_details(ids, on_page)}

    def _kept_details(self, local_id: str) -> Optional[Dict[str, str]]:
        """A library's kept read with the titles this client changed read again, in the listing's
        order. None when there is none, it is too old, or a changed title gave no record."""
        read_at, kept = self._details_cache.get(local_id) or (0.0, None)
        if kept is None or time.monotonic() - read_at > DETAILS_AGE:
            self._details_cache.pop(local_id, None)
            return None
        changed = self._take_changed(kept)
        fresh = self._texts(changed) if changed else {}
        if len(fresh) != len(changed):  # gone from the server, or no answer: the library is read whole
            self._details_cache.pop(local_id, None)
            return None
        kept.update(fresh)
        return kept

    def _library_details(self, local_id: str, on_page: Optional[Callable[[int], None]] = None) -> Iterator[Dict[str, Any]]:
        """Every title of a library, one at a time. The read is kept for a while and only the
        titles this client changed are read again, so a job's item, season, episode and media
        listings cost one read."""
        with self._details_lock:
            kept = self._kept_details(local_id)
            if kept is None:
                read_at = time.monotonic()
                ids = list(dict.fromkeys(str(row["id"]) for row in self._summaries({"library_id": local_id}) if row.get("id")))
                self._take_changed(ids)  # this read holds their changes
                kept = self._texts(ids, on_page)
                if len(kept) == len(ids):  # a short read is no answer: not kept
                    self._details_cache[local_id] = (read_at, kept)
            texts = list(kept.values())
        return (json.loads(text) for text in texts)

    def _detail(self, item_id: str) -> Optional[Dict[str, Any]]:
        data = self._request("GET", f"/api/v1/media/{item_id}", missing_ok=True)
        return data if isinstance(data, dict) else None

    def _show_folder(self, file_path: str, library: Optional[MediaServerLibrary]) -> Optional[str]:
        """A show's own folder: the first folder of an episode's path under its library root."""
        for root in (library.locations if library else []):
            base = root.rstrip("/")
            if file_path.startswith(base + "/"):
                first, _, rest = file_path[len(base) + 1:].partition("/")
                return f"{base}/{first}" if rest else base
        return None

    def _parse_title(self, detail: Dict[str, Any], library: Optional[MediaServerLibrary] = None) -> MediaServerItem:
        item_id = str(detail.get("id") or "")
        library = library or self._library(str(detail.get("library_id") or "") or None)
        item_type = KIND_MAP.get(str(detail.get("media_type") or ""), str(detail.get("media_type") or ""))
        # Tofa keeps listing a file for days after it has left the disk
        files = [str(f["file_path"]) for f in detail.get("files") or [] if isinstance(f, dict) and f.get("file_path") and f.get("available", True)]
        if item_type == "show":
            folder = self._show_folder(files[0], library) if files else None
            paths = [folder] if folder else []
        else:
            paths = files
        return MediaServerItem(
            item_id=item_id,
            item_type=item_type,
            title=str(detail.get("title") or ""),
            year=_year(detail.get("release_date")) or detail.get("scan_year_hint"),
            provider_ids=_provider_ids(detail),
            library_key=self.global_library_key(library.key) if library else None,
            library_name=library.title if library else None,
            paths=paths,
            added_at=detail.get("added_at"),
            release_date=detail.get("release_date"),
            thumb_path=f"/api/v1/artwork/{item_id}/poster" if detail.get("poster_path") else None,
            original_title=str(detail.get("original_title") or "").strip() or None,
            ratings=_ratings(detail),
            content_rating=str(detail.get("content_rating") or "").strip() or None,
            image_tag=_image_tag(detail.get("poster_path")),
            native={},  # no record rides on an item: a dict marks a server that tags its images
            client=self,
        )

    def _parse_season(self, show: MediaServerItem, season: Dict[str, Any]) -> MediaServerItem:
        episodes = [e for e in season.get("episodes") or [] if isinstance(e, dict)]
        with_files = sum(1 for e in episodes if _has_file(e))
        number = season.get("season_number")
        return MediaServerItem(
            item_id=str(season.get("id") or ""),
            item_type="season",
            title=str(season.get("title") or f"Season {number}"),
            library_key=show.library_key,
            library_name=show.library_name,
            index=number,
            parent_title=show.title,
            parent_id=show.item_id,
            release_date=season.get("air_date"),
            child_count=len(episodes),
            thumb_path=f"/cache/{season['poster_path']}" if season.get("poster_path") else None,
            virtual=with_files == 0,  # Tofa lists a season it knows of before any episode is on disk: like Jellyfin's missing episodes
            image_tag=_image_tag(season.get("poster_path")),
            native={},
            client=self,
        )

    def _parse_episode(self, show: MediaServerItem, season: Dict[str, Any], episode: Dict[str, Any]) -> MediaServerItem:
        files = [f for f in episode.get("files") or [] if isinstance(f, dict) and f.get("available", True)]
        return MediaServerItem(
            item_id=str(episode.get("id") or ""),
            item_type="episode",
            title=str(episode.get("title") or ""),
            provider_ids={"tmdb": str(episode["tmdb_episode_id"])} if episode.get("tmdb_episode_id") else {},
            library_key=show.library_key,
            library_name=show.library_name,
            index=episode.get("episode_number"),
            parent_title=show.title,
            parent_id=show.item_id,
            show_id=show.item_id,
            season_index=season.get("season_number"),
            paths=[str(f["file_path"]) for f in files if f.get("file_path")],
            release_date=episode.get("air_date"),
            thumb_path=f"/cache/{episode['still_path']}" if episode.get("still_path") else None,
            virtual=not files,
            image_tag=_image_tag(episode.get("still_path")),
            native={},
            client=self,
        )

    @staticmethod
    def _seasons_of(detail: Dict[str, Any]) -> List[Dict[str, Any]]:
        return [s for s in detail.get("seasons") or [] if isinstance(s, dict)]

    def _episodes_of(self, show: MediaServerItem, detail: Dict[str, Any]) -> List[MediaServerItem]:
        """A show's episodes that have a file (a listed one without has no card to badge)."""
        episodes = [
            self._parse_episode(show, season, episode)
            for season in self._seasons_of(detail)
            for episode in season.get("episodes") or []
            if isinstance(episode, dict)
        ]
        return [episode for episode in episodes if not episode.virtual]

    def get_library_items(
        self, library_key: str, item_types: Optional[List[str]] = None
    ) -> List[MediaServerItem]:
        local_id = self._local_library_id(library_key)
        library = self._library(local_id) or MediaServerLibrary(key=local_id, title="", type="")
        return [self._parse_title(detail, library) for detail in self._library_details(local_id)]

    def _parse_collection(self, row: Dict[str, Any]) -> MediaServerItem:
        poster = str(row.get("poster_url") or "")
        tmdb_id = row.get("tmdb_collection_id")
        return MediaServerItem(
            item_id=str(row["id"]),
            item_type="collection",
            title=str(row.get("name") or ""),
            provider_ids={"tmdb": str(tmdb_id)} if tmdb_id else {},
            library_key=self.global_library_key(COLLECTIONS_KEY),
            library_name="Collections",
            child_count=row.get("item_count"),
            thumb_path=f"/cache/{poster}" if poster and "://" not in poster else None,
            image_tag=_image_tag(poster),
            native={},
            client=self,
        )

    @staticmethod
    def _own_collection(row: Dict[str, Any]) -> Dict[str, Any]:
        """A collection someone made on the server, shaped like the ones Tofa makes itself: its
        poster is `poster_path` (`poster_paths` are its members' posters)."""
        return {**row, "kind": "custom", "poster_url": row.get("poster_path")}

    def get_collections(self, library_key: Optional[str] = None) -> List[MediaServerItem]:
        """Every collection the server shows, from its three kinds: a TMDB franchise and a Tofa
        universe ("curated", listed only when asked for) carry an id of their own kind; a
        collection someone made carries a UUID and sits in a list of its own."""
        # Tofa collections are server-global; library_key is accepted for interface parity
        data = self._request("GET", "/api/v1/collections", params={"curated": "true"})
        rows = [row for row in (data.get("collections") if isinstance(data, dict) else None) or [] if isinstance(row, dict)]
        made = self._request("GET", "/api/v1/collections/custom")
        rows += [self._own_collection(row) for row in (made.get("collections") if isinstance(made, dict) else None) or [] if isinstance(row, dict)]
        return [self._parse_collection(row) for row in rows if row.get("id")]

    def _collection_member_ids(self, collection_id: str) -> List[str]:
        """The titles of a collection that are in the library."""
        made = bool(_UUID.fullmatch(str(collection_id)))
        path = f"/api/v1/collections/{'custom/' if made else ''}{quote(str(collection_id), safe='')}"
        data = self._request("GET", path, missing_ok=True)
        rows = data.get("items") if isinstance(data, dict) else None
        key = "id" if made else "local_media_id"
        return [str(row[key]) for row in rows or [] if isinstance(row, dict) and row.get(key)]

    def get_collection_items(self, collection: MediaServerItem) -> List[MediaServerItem]:
        return [self._parse_title(detail) for detail in self._details(self._collection_member_ids(collection.item_id))]

    def collected_item_ids(self, library_key: str) -> Optional[Set[str]]:
        # Collections are the server's: every member of every one of them
        found: Set[str] = set()
        for collection in self.get_collections(library_key):
            found |= set(self._collection_member_ids(collection.item_id))
        return found

    def find_by_field(
        self, field: str, value: str, library_key: str, include_collections: bool = True
    ) -> List[MediaServerItem]:
        # Genres and studios only: Tofa has no labels, and its collections carry neither
        key = FIELD_KEYS.get(field)
        if not key:
            return []
        local_id = self._local_library_id(library_key)
        library = self._library(local_id)
        wanted = value.strip().lower()
        return [
            self._parse_title(detail, library)
            for detail in self._library_details(local_id)
            if wanted in {str(v).strip().lower() for v in detail.get(key) or []}
        ]

    def field_values(self, field: str, library_key: str) -> List[str]:
        if field not in FIELD_KEYS and field != "content_rating":
            return []
        details = self._library_details(self._local_library_id(library_key))
        if field == "content_rating":
            return sorted({str(detail["content_rating"]) for detail in details if detail.get("content_rating")})
        return sorted({str(v) for detail in details for v in detail.get(FIELD_KEYS[field]) or [] if v})

    def get_seasons(self, show: MediaServerItem) -> List[MediaServerItem]:
        detail = self._detail(show.item_id)
        return [self._parse_season(show, season) for season in self._seasons_of(detail or {})]

    def get_library_seasons(self, library_key: str) -> List[MediaServerItem]:
        local_id = self._local_library_id(library_key)
        library = self._library(local_id)
        seasons: List[MediaServerItem] = []
        for detail in self._library_details(local_id):
            show = self._parse_title(detail, library)
            seasons.extend(self._parse_season(show, season) for season in self._seasons_of(detail))
        return seasons

    def get_library_episodes(self, library_key: str) -> List[MediaServerItem]:
        local_id = self._local_library_id(library_key)
        library = self._library(local_id)
        episodes: List[MediaServerItem] = []
        for detail in self._library_details(local_id):
            episodes.extend(self._episodes_of(self._parse_title(detail, library), detail))
        return episodes

    def get_episodes(self, show: MediaServerItem) -> List[MediaServerItem]:
        detail = self._detail(show.item_id)
        return self._episodes_of(show, detail) if detail else []

    def find_episode(self, show: MediaServerItem, season_index: int, index: int) -> Optional[MediaServerItem]:
        return next((e for e in self.get_episodes(show) if e.season_index == season_index and e.index == index), None)

    def get_item(self, item_id: str) -> Optional[MediaServerItem]:
        """A title, season or episode by its id; a collection by its own kind of id."""
        if not _UUID.fullmatch(str(item_id)):
            data = self._request("GET", f"/api/v1/collections/{quote(str(item_id), safe='')}", missing_ok=True)
            return self._parse_collection(data) if isinstance(data, dict) and data.get("id") else None
        # The batch read takes any of the three ids: a season's or episode's answers with its show, and says which it matched
        rows = self._request("POST", "/api/v1/media/batch", json={"ids": [str(item_id)]})
        detail = rows[0] if isinstance(rows, list) and rows and isinstance(rows[0], dict) else None
        if detail is None:
            # A collection someone made carries a UUID too
            made = self._request("GET", f"/api/v1/collections/custom/{item_id}", missing_ok=True)
            return self._parse_collection(self._own_collection(made)) if isinstance(made, dict) and made.get("id") else None
        title = self._parse_title(detail)
        matched = str((detail.get("batch_match") or {}).get("kind") or "")
        if matched not in SHOW_PART_TYPES:
            return title
        for season in self._seasons_of(detail):
            if matched == "season" and str(season.get("id")) == str(item_id):
                return self._parse_season(title, season)
            for episode in season.get("episodes") or [] if matched == "episode" else []:
                if isinstance(episode, dict) and str(episode.get("id")) == str(item_id):
                    return self._parse_episode(title, season, episode)
        return None

    def poster_image_size(self, item: MediaServerItem) -> Optional[int]:
        """Tofa stores an uploaded image byte for byte, so a size that matches the placed file
        identifies our upload."""
        path = str(item.image_tag or "").partition("tofa:")[2]
        if not path:
            return None
        try:
            response = self.session.request("HEAD", f"{self.url}/cache/{path}", headers={"Accept": "*/*"}, timeout=self.timeout)
            response.raise_for_status()
            return int(response.headers.get("Content-Length"))
        except (requests.exceptions.RequestException, TypeError, ValueError):
            return None

    def _named_collections(self, title: Optional[str]) -> List[MediaServerItem]:
        lowered = (title or "").strip().lower()
        return [c for c in self.get_collections() if c.title.strip().lower() == lowered] if lowered else []

    def _scoped(self, library_keys: Optional[List[str]]) -> List[Optional[MediaServerLibrary]]:
        """The libraries a search covers: the selected ones, or [None] for the whole server."""
        if not library_keys:
            return [None]
        return [library for library in self.get_libraries() if self._library_selected(library, library_keys)]

    def _title_hits(self, title: str, kind: Optional[str], library: Optional[MediaServerLibrary]) -> List[Dict[str, Any]]:
        params: Dict[str, Any] = {"q": title}
        if kind:
            params["media_type"] = kind
        if library:
            params["library_id"] = library.key
        return self._summaries(params, limit=PAGE_SIZE)

    def find_by_provider_ids(
        self,
        provider_ids: Dict[str, str],
        media_type: str,
        library_keys: Optional[List[str]] = None,
        title: Optional[str] = None,
        year: Optional[int] = None,
    ) -> List[MediaServerItem]:
        if (media_type or "").lower() in COLLECTION_TYPES:
            return self._named_collections(title)
        wanted = {k.lower(): str(v) for k, v in (provider_ids or {}).items() if v}
        if not wanted:
            return []
        kind = MEDIA_TYPE_PARAMS.get((media_type or "").lower())

        # Pass 1: title search, then match provider ids on the full records
        # (a listing row carries the TMDB id alone, so that narrows the read where it is wanted)
        if title:
            results: List[MediaServerItem] = []
            for library in self._scoped(library_keys):
                rows = self._title_hits(title, kind, library)
                if wanted.get("tmdb"):
                    rows = [row for row in rows if str(row.get("tmdb_id") or "") == wanted["tmdb"]]
                details = self._details([str(row["id"]) for row in rows if row.get("id")])
                results.extend(
                    self._parse_title(detail, library) for detail in details
                    if provider_ids_match(wanted, _provider_ids(detail))
                )
            if results:
                return results

        # Pass 2: walk the candidate libraries' file listing, which carries every id
        wanted_type = KIND_MAP.get(kind or "")
        results = []
        for library in self.get_libraries():
            if library.type != wanted_type if wanted_type else library.type not in LIBRARY_TYPES:
                continue
            if library_keys and not self._library_selected(library, library_keys):
                continue
            ids: List[str] = []
            after: Optional[str] = None
            while True:
                params: Dict[str, Any] = {"library_id": library.key, "limit": FILES_PAGE}
                if after:
                    params["after"] = after
                data = self._request("GET", "/api/v1/media/files", params=params)
                if not isinstance(data, dict):
                    break
                for row in data.get("items") or []:
                    media_id = str(row.get("media_id") or "") if isinstance(row, dict) else ""
                    row_ids = {name: str(row.get(f"{name}_id") or "") for name in ID_PROVIDERS} if media_id else {}
                    if media_id and media_id not in ids and provider_ids_match(wanted, row_ids):
                        ids.append(media_id)
                after = data.get("next_after")
                if not after:
                    break
            results.extend(self._parse_title(detail, library) for detail in self._details(ids))
        return results

    def find_by_title(
        self,
        title: str,
        media_type: Optional[str] = None,
        library_keys: Optional[List[str]] = None,
    ) -> List[MediaServerItem]:
        kind = MEDIA_TYPE_PARAMS.get((media_type or "").lower())
        results: List[MediaServerItem] = []
        for library in self._scoped(library_keys):
            rows = self._title_hits(title, kind, library)
            details = self._details([str(row["id"]) for row in rows if row.get("id")])
            results.extend(self._parse_title(detail, library) for detail in details)
        return results

    def search(
        self,
        query: str,
        media_types: Optional[List[str]] = None,
        limit: int = 30,
    ) -> List[MediaServerItem]:
        wanted = [t.lower() for t in media_types or TITLE_TYPES]
        kinds = {MEDIA_TYPE_PARAMS[t] for t in wanted if t in MEDIA_TYPE_PARAMS}
        results: List[MediaServerItem] = []
        if kinds:
            params: Dict[str, Any] = {"q": query}
            if len(kinds) == 1:
                params["media_type"] = next(iter(kinds))
            rows = self._summaries(params, limit=max(1, limit))
            results.extend(self._parse_title(detail) for detail in self._details([str(row["id"]) for row in rows if row.get("id")]))
        if any(t in COLLECTION_TYPES for t in wanted):
            lowered = query.strip().lower()
            results.extend(c for c in self.get_collections() if lowered and lowered in c.title.lower())
        return results[:limit]

    def _title_lock(self, title_id: str) -> threading.RLock:
        """One change at a time per title, its seasons and episodes included: Tofa refreshes a
        title in the background and writes its seasons back as they were when it started."""
        with self._locks_guard:
            return self._title_locks.setdefault(str(title_id), threading.RLock())

    def _last_refresh(self, title_id: str) -> str:
        data = self._request("GET", f"/api/v1/media/{title_id}/refresh-status", missing_ok=True)
        return str(((data.get("last_refresh") if isinstance(data, dict) else None) or {}).get("id") or "")

    def _await_refresh(self, title_id: str, before: str) -> None:
        """Wait until a refresh Tofa started is in its records (it answers at once and works on)."""
        for _ in range(REFRESH_POLLS):
            if self._last_refresh(title_id) != before:
                break
            time.sleep(0.5)

    def _refresh(self, title_id: str) -> bool:
        """Refresh a title and wait until Tofa is done with it."""
        before = self._last_refresh(title_id)
        if self._request("POST", f"/api/v1/media/{title_id}/refresh") is None:
            return False
        self._await_refresh(title_id, before)
        return True

    def _artwork_scope(self, item: MediaServerItem, kind: str) -> Optional[Tuple[str, Dict[str, Any]]]:
        """Where a title's, season's or episode's image of this kind lives: (title id, query).
        A season carries a poster only, an episode its still only."""
        if item.item_type == "season":
            if kind != IMAGE_KIND_POSTER or not item.parent_id or item.index is None:
                return None
            return str(item.parent_id), {"type": "poster", "season_number": item.index}
        if item.item_type == "episode":
            show_id = item.show_id or item.parent_id
            if kind not in (IMAGE_KIND_POSTER, IMAGE_KIND_CARD) or not show_id:
                return None
            return str(show_id), {"type": "still", "episode_id": item.item_id}
        image_type = IMAGE_TYPE_MAP.get(kind)
        if not image_type or item.item_type not in LIBRARY_TYPES:
            return None
        return str(item.item_id), {"type": image_type}

    def takes_image(self, item: MediaServerItem, kind: str) -> bool:
        if item.item_type == "collection":
            return kind in (IMAGE_KIND_POSTER, IMAGE_KIND_BACKGROUND)  # a Tofa collection has no logo
        return self._artwork_scope(item, kind) is not None

    def upload_image(self, item: MediaServerItem, kind: str, filepath: str) -> bool:
        collection = item.item_type == "collection"
        scope = None if collection else self._artwork_scope(item, kind)
        if (collection and kind not in (IMAGE_KIND_POSTER, IMAGE_KIND_BACKGROUND)) or (not collection and scope is None):
            if self.logger:
                self.logger.warning(f"Tofa does not support '{kind}' images on a {item.item_type}, skipping {item.title}")
            return False
        try:
            raw = Path(filepath).read_bytes()
        except OSError as ex:
            if self.logger:
                self.logger.error(f"Cannot read {filepath}: {ex}")
            return False
        name = Path(filepath).name
        files = {"file": (name, raw, CONTENT_TYPES.get(Path(filepath).suffix.lower(), "image/jpeg"))}
        if collection:  # no title's record holds a collection's image
            return self._request("PUT", f"/api/v1/collections/{item.item_id}/artwork/{IMAGE_TYPE_MAP[kind]}", files=files) is not None
        title_id, query = scope
        # replace: Tofa deletes our earlier uploads of this image with their files, instead of keeping each as a choice
        with self._title_lock(title_id):
            result = self._request("POST", f"/api/v1/media/{title_id}/artwork/upload", params={**query, "replace": "true"}, files=files)
        self._changed_title(title_id)
        return result is not None

    def _candidates(self, title_id: str, query: Dict[str, Any]) -> List[Dict[str, Any]]:
        data = self._request("GET", f"/api/v1/media/{title_id}/artwork", params=query)
        rows = data.get("candidates") if isinstance(data, dict) else None
        return [row for row in rows or [] if isinstance(row, dict) and row.get("image_type") == query.get("type")]

    def _choose(self, title_id: str, query: Dict[str, Any], candidate: Dict[str, Any]) -> bool:
        body = {"image_type": query["type"], **{k: v for k, v in query.items() if k != "type"}}
        body.update({"url": candidate["url"]} if candidate.get("url") else {"path": candidate.get("path")})
        with self._title_lock(title_id):
            chosen = self._request("POST", f"/api/v1/media/{title_id}/artwork", json=body) is not None
        self._changed_title(title_id)
        return chosen

    @staticmethod
    def _own_candidate(candidates: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        """Tofa's own image among the choices it lists, never an upload or a frame it cut from
        the video ("generated"): the one it shows now, else its primary provider one, else the
        first it has. A poster's provider images come with an address ("online"); an episode's
        stills, and an image picked before, sit in Tofa's own store and come with a path
        ("provider", "manual")."""
        own = [c for c in candidates if c.get("source") not in ("upload", FRAME_SOURCE)]
        online = [c for c in own if c.get("source") == "online"]
        return (
            next((c for c in own if c.get("selected")), None)
            or next((c for c in online if c.get("is_primary")), None)
            or (online[0] if online else own[0] if own else None)
        )

    def selected_image_key(self, item: MediaServerItem, kind: str) -> str:
        """The path of the image Tofa shows: a new path whenever the image is replaced."""
        if item.item_type in LIBRARY_TYPES:
            detail = self._detail(item.item_id) or {}
            return str(detail.get(IMAGE_FIELDS.get(kind, "")) or "")
        scope = self._artwork_scope(item, kind)
        if scope is None:
            return ""
        chosen = next((c for c in self._candidates(*scope) if c.get("selected")), None)
        return str((chosen or {}).get("path") or (chosen or {}).get("url") or "")

    def selected_poster_key(self, item: MediaServerItem) -> str:
        return self.selected_image_key(item, IMAGE_KIND_POSTER)

    def _await_own(self, title_id: str, query: Dict[str, Any]) -> None:
        """Wait until Tofa shows an image of its own where an upload was deleted. It fetches that
        image after its refresh is in the records, and only then writes a show's seasons back."""
        for _ in range(REFRESH_POLLS):
            candidates = self._candidates(title_id, query)
            if not candidates or any(c.get("selected") for c in candidates):
                break
            time.sleep(0.5)

    def _delete_upload(self, title_id: str, query: Dict[str, Any], path: str) -> bool:
        """Delete an uploaded image with its file: Tofa unlocks the image and shows its own
        again, a title's or a season's through a refresh it starts itself. False when `path`
        is no upload of this item."""
        if not path:
            return False
        params = {"path": path, **{k: v for k, v in query.items() if k != "type"}}
        with self._title_lock(title_id):
            before = "" if "episode_id" in params else self._last_refresh(title_id)  # a still comes back without a refresh
            data = self._request("DELETE", f"/api/v1/media/{title_id}/artwork", params=params, missing_ok=True)
            removed = isinstance(data, dict) and bool(data.get("removed"))
            if removed and data.get("refreshing"):
                self._await_refresh(title_id, before)
                self._await_own(title_id, query)
        self._changed_title(title_id)
        return removed

    def _reset_child(self, item: MediaServerItem, kind: str, already: Optional[Set[str]]) -> bool:
        """A season poster or episode still back to Tofa's own: the upload it shows is deleted.
        Where that cannot be, its provider image is chosen again."""
        scope = self._artwork_scope(item, kind)
        if scope is None:
            return False
        with self._title_lock(scope[0]):  # after its show's refresh, never during
            candidates = self._candidates(*scope)
            chosen = next((c for c in candidates if c.get("selected")), None)
            if chosen is not None and chosen.get("source") != "upload":
                if already is not None:
                    already.add(kind)
                return True
            if chosen is not None and self._delete_upload(scope[0], scope[1], str(chosen.get("path") or "")):
                return True
            own = self._own_candidate(candidates)
            return own is not None and self._choose(scope[0], scope[1], own)

    def reset_images(self, item: MediaServerItem, kinds: List[str], *, unlocked: bool = False,
                     already: Optional[Set[str]] = None) -> Dict[str, bool]:
        """Put each image kind back to Tofa's own. An uploaded image is deleted with its file and
        Tofa shows its own again. An image picked on the server is a locked field: unlocked,
        one refresh brings Tofa's image back. squareart has no Tofa equivalent."""
        if item.item_type == "collection":
            return {
                kind: kind in (IMAGE_KIND_POSTER, IMAGE_KIND_BACKGROUND)
                and self._request("DELETE", f"/api/v1/collections/{item.item_id}/artwork/{IMAGE_TYPE_MAP[kind]}") is not None
                for kind in kinds
            }
        if item.item_type in SHOW_PART_TYPES:
            return {kind: self._reset_child(item, kind, already) for kind in kinds}
        if item.item_type not in LIBRARY_TYPES:
            return {kind: False for kind in kinds}
        detail = self._detail(item.item_id)
        if detail is None:
            return {kind: False for kind in kinds}
        locked = set(detail.get("locked_fields") or [])
        done: Dict[str, bool] = {}
        fields: List[str] = []
        for kind in kinds:
            field = IMAGE_FIELDS.get(kind)
            if not field:
                done[kind] = False
            elif field not in locked:
                done[kind] = True
                if already is not None:
                    already.add(kind)
            elif self._delete_upload(str(item.item_id), {"type": IMAGE_TYPE_MAP[kind]}, str(detail.get(field) or "")):
                done[kind] = True
            else:
                fields.append(field)
        if fields:
            with self._title_lock(item.item_id):
                ok = (
                    self._request("POST", f"/api/v1/media/{item.item_id}/unlock", json={"fields": fields}) is not None
                    and self._refresh(str(item.item_id))
                )
            self._changed_title(str(item.item_id))
            done.update({kind: ok for kind in kinds if IMAGE_FIELDS.get(kind) in fields})
        return done

    def reset_image(self, item: MediaServerItem, kind: str) -> bool:
        return self.reset_images(item, [kind]).get(kind, False)

    def reset_poster(self, item: MediaServerItem) -> bool:
        return self.reset_image(item, IMAGE_KIND_POSTER)

    # ── media details (resolution, HDR, audio) for the overlays ──
    @staticmethod
    def _media_file(data: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """One movie's or episode's file. Tofa reports a frame size ("1920x816") rather than a
        resolution name, and language codes as the file carries them."""
        from services.overlays.media import frame_resolution

        if not data.get("file_path") or not data.get("available", True):
            return None
        across, _, down = str(data.get("resolution") or "").lower().partition("x")
        width = _number(across) or _number(data.get("active_width"))
        height = _number(down) or _number(data.get("height")) or _number(data.get("active_height"))
        audio = [t for t in data.get("audio_tracks") or [] if isinstance(t, dict)]
        subtitles = [t for t in data.get("subtitle_tracks") or [] if isinstance(t, dict)]

        def spoken(tracks: List[Dict[str, Any]]) -> List[str]:
            found: List[str] = []
            for track in tracks:
                code = str(track.get("language") or "").lower()
                if code and code not in found:
                    found.append(code)
            return found

        titles: List[str] = []
        for track in audio:
            # The track's own title, plus the codec and profile as the file-name patterns expect them ("EAC3", "DTS-HD MA")
            named = " ".join(str(v) for v in (str(track.get("codec") or "").upper(), track.get("profile"), "Atmos" if track.get("atmos") else "") if v)
            titles += [str(t) for t in (track.get("title"), named) if t]
        dovi = data.get("dolby_vision_profile") is not None
        return {
            "resolution": frame_resolution(width, height),
            "hdr": dovi or bool(data.get("hdr")),
            "dovi": dovi,
            "path": str(data["file_path"]),
            "audio_titles": titles,
            "video_codec": str(data.get("video_codec") or "").lower(),
            "channels": max([_number(t.get("channels")) for t in audio] + [0.0]),
            "aspect": round(_number(data.get("display_aspect_ratio")) or (width / height if width and height else 0.0), 2),
            "minutes": _number(data.get("duration_ms")) / 60_000,
            "bitrate": _number(data.get("bitrate")) / 1_000_000,  # Mbps
            "width": width,
            "height": height,
            "audio_languages": spoken(audio),
            "subtitle_languages": spoken(subtitles),
        }

    def _title_media(self, detail: Dict[str, Any]) -> Dict[str, List[Dict[str, Any]]]:
        """A title's files by owner: a movie under its own id, an episode under its own, its
        season's and its show's."""
        out: Dict[str, List[Dict[str, Any]]] = {}
        title_id = str(detail.get("id") or "")
        if detail.get("media_type") != "tv":
            entries = [e for e in (self._media_file(f) for f in detail.get("files") or [] if isinstance(f, dict)) if e]
            if entries:
                out[title_id] = entries
            return out
        for season in self._seasons_of(detail):
            for episode in season.get("episodes") or []:
                for data in (episode.get("files") or []) if isinstance(episode, dict) else []:
                    entry = self._media_file(data) if isinstance(data, dict) else None
                    if entry is None:
                        continue
                    for owner in (title_id, season.get("id"), episode.get("id")):
                        if owner:
                            out.setdefault(str(owner), []).append(entry)
        return out

    def library_media(self, library_key: str, on_page: Optional[Callable[[int], None]] = None) -> Dict[str, List[Dict[str, Any]]]:
        out: Dict[str, List[Dict[str, Any]]] = {}
        for detail in self._library_details(self._local_library_id(library_key), on_page):
            out.update(self._title_media(detail))
        return out

    def item_media(self, item: MediaServerItem) -> List[Dict[str, Any]]:
        title_id = item.item_id if item.item_type in LIBRARY_TYPES else item.show_id or item.parent_id
        if not title_id or item.item_type not in (*LIBRARY_TYPES, *SHOW_PART_TYPES):
            return []
        detail = self._detail(str(title_id))
        return self._title_media(detail).get(str(item.item_id), []) if detail else []

    def _download(self, url: str) -> Optional[bytes]:
        try:
            resp = requests.get(url, timeout=self.timeout)  # the provider's address, not the server: no API key sent
            resp.raise_for_status()
        except requests.exceptions.RequestException as ex:
            if self.logger:
                self.logger.debug(f"Could not download a provider poster ({ex})")
            return None
        return resp.content or None

    def _fetch_image(self, ref: str) -> Optional[bytes]:
        """An image Tofa lists as a choice: at a provider's address, or at a path in its own store."""
        if "://" in ref:
            return self._download(ref)
        try:
            # The image route refuses a request that only accepts JSON
            resp = self.session.request("GET", f"{self.url}/cache/{ref.lstrip('/')}", headers={"Accept": "*/*"}, timeout=self.timeout)
            resp.raise_for_status()
        except requests.exceptions.RequestException as ex:
            if self.logger:
                self.logger.debug(f"Could not read {ref} from Tofa ({ex})")
            return None
        return resp.content or None

    def server_poster(self, item: MediaServerItem, ref: str = "", frame: bool = False) -> Optional[Tuple[str, bytes]]:
        """Tofa's clean source for a poster or an episode card is an image it lists as a choice
        and did not get from an upload: the one `ref` names (an address or a path) while that
        still works, else its own. A still cut from the video is the source only with `frame`,
        for an episode with nothing else: it stays listed beside an upload."""
        tried = ""
        if ref and not self.is_video_frame(ref):
            raw = self._fetch_image(ref)
            if raw:
                return ref, raw
            tried = ref
        scope = self._artwork_scope(item, IMAGE_KIND_POSTER)
        candidates = self._candidates(*scope) if scope else []
        own = self._own_candidate(candidates)
        if own is None and frame:
            cut = [c for c in candidates if c.get("source") == FRAME_SOURCE]
            own = next((c for c in cut if ref and c.get("path") == ref), cut[0] if cut else None)
        found = str((own or {}).get("url") or (own or {}).get("path") or "")
        if found and found != tried:
            raw = self._fetch_image(found)
            if raw:
                return found, raw
        return None

    def is_video_frame(self, ref: str) -> bool:
        return str(ref or "").rpartition("/")[2].startswith(FRAME_NAME)

    def restore_server_poster(self, item: MediaServerItem, ref: str = "") -> bool:
        """Our upload is deleted, so it is not left listed as a choice, and Tofa shows its own
        again. `ref` is chosen only where Tofa then shows another image (one picked on the
        server before the upload), or shows none and `ref` is a still cut from the video."""
        scope = self._artwork_scope(item, IMAGE_KIND_POSTER)
        if scope is None:
            return self.reset_poster(item)
        pick = {"url": ref} if "://" in ref else {"path": ref}
        with self._title_lock(scope[0]):
            shown = self._shown(scope)
            if shown.get("source") == "upload" and self._delete_upload(scope[0], scope[1], str(shown.get("path") or "")):
                shown = self._shown(scope)
                if ref and (shown or self.is_video_frame(ref)) and ref not in (shown.get("url"), shown.get("path")):
                    self._choose(scope[0], scope[1], pick)
                return True
            if ref and self._choose(scope[0], scope[1], pick):
                return True
        return self.reset_poster(item)

    def _shown(self, scope: Tuple[str, Dict[str, Any]]) -> Dict[str, Any]:
        """The choice Tofa shows for an image, {} when it shows none."""
        return next((c for c in self._candidates(*scope) if c.get("selected")), {})

    def image_url(self, item: MediaServerItem, max_width: Optional[int] = None) -> Optional[str]:
        if not item.thumb_path:
            return None
        if max_width and item.thumb_path.startswith("/api/v1/artwork/"):
            return f"{item.thumb_path}?w={max_width}"
        return item.thumb_path
