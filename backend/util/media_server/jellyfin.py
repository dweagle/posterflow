import base64
import logging
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

import requests

from util.image_types import IMAGE_CONTENT_TYPES
from util.media_server.client import MediaServerClient
from util.media_server.listings import KeptListings
from util.media_server.types import (
    IMAGE_KIND_BACKGROUND,
    IMAGE_KIND_LOGO,
    IMAGE_KIND_POSTER,
    SERVER_CAPABILITIES,
    MediaServerInfo,
    MediaServerItem,
    MediaServerLibrary,
    provider_ids_match,
)
from util.media_types import TITLE_TYPES

logging.getLogger("requests").setLevel(logging.WARNING)

# Jellyfin ImageType per image kind; squareart has no Jellyfin equivalent
IMAGE_TYPE_MAP = {
    IMAGE_KIND_POSTER: "Primary",
    IMAGE_KIND_LOGO: "Logo",
    IMAGE_KIND_BACKGROUND: "Backdrop",
}

ITEM_KIND_MAP = {
    "Movie": "movie",
    "Series": "show",
    "Season": "season",
    "BoxSet": "collection",
}

LIBRARY_TYPE_MAP = {"movies": "movie", "tvshows": "show"}

MEDIA_TYPE_TO_ITEM_KINDS = {
    "movie": ["Movie"],
    "movies": ["Movie"],
    "show": ["Series"],
    "shows": ["Series"],
    "collection": ["BoxSet"],
    "collections": ["BoxSet"],
}

CONTENT_TYPES = IMAGE_CONTENT_TYPES

ITEM_FIELDS = "ProviderIds,Path,Tags,DateCreated,OriginalTitle,OfficialRating"
EPISODE_FIELDS = "Path,DateCreated,OfficialRating"
PAGE_SIZE = 500


def build_auth_header(token: str, app_version: str = "") -> str:
    """Jellyfin auth header. X-Emby-Token/api_key are legacy-gated in modern servers; this form always works."""
    version = app_version or "unknown"
    return (
        f'MediaBrowser Client="Posterflow", Device="Posterflow", '
        f'DeviceId="posterflow", Version="{version}", Token="{token}"'
    )


def normalize_provider_ids(provider_ids: Optional[Dict[str, Any]]) -> Dict[str, str]:
    """Lowercase Jellyfin ProviderIds keys (Tmdb/Tvdb/Imdb) to tmdb/tvdb/imdb."""
    out: Dict[str, str] = {}
    for key, value in (provider_ids or {}).items():
        if value is None or str(value).strip() == "":
            continue
        out[str(key).strip().lower()] = str(value).strip()
    return out


def _ratings(data: Dict[str, Any]) -> Dict[str, float]:
    """Ratings Jellyfin holds for an item, on a 0-10 scale: CommunityRating is 0-10 already,
    CriticRating is a 0-100 percentage."""
    out: Dict[str, float] = {}
    try:
        if data.get("CommunityRating") is not None:
            out["audience"] = float(data["CommunityRating"])
        if data.get("CriticRating") is not None:
            out["critic"] = float(data["CriticRating"]) / 10.0
    except (TypeError, ValueError):
        pass
    return out


class JellyfinClient(MediaServerClient):
    """Jellyfin REST client (10.9+; verified against the v12 OpenAPI spec)."""

    server_type = "jellyfin"
    capabilities = SERVER_CAPABILITIES[server_type]
    card_crop = 218  # the season page shows the middle of a card: 150 px cut off each side, 218 on a phone (the overlay page's dotted lines)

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
                "Authorization": build_auth_header(api_key, app_version),
            }
        )

        self._libraries_cache: Optional[List[MediaServerLibrary]] = None
        self._libraries_unanswered = False  # the last library list request got no answer
        self._user_id_cache: Optional[str] = None
        self._language_cache: Optional[Dict[str, str]] = None
        self._server_language: Optional[str] = None
        self.failed_requests = 0  # requests given up on; a listing then comes back empty, which is no answer
        self._listings = KeptListings(lambda: self.failed_requests)  # each library's movies or shows, by library id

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
        data: Any = None,
        headers: Optional[Dict[str, str]] = None,
    ) -> Optional[Any]:
        try:
            return self._send(method, path, params, data, headers)
        finally:
            if method != "GET":  # a change, gone through or not: every library is read again at the next listing
                self._listings.changed()

    def _send(self, method: str, path: str, params: Optional[Dict[str, Any]], data: Any, headers: Optional[Dict[str, str]]) -> Optional[Any]:
        endpoint = f"{self.url}{path}"
        for i in range(self.max_retries):
            try:
                response = self.session.request(
                    method, endpoint, params=params, data=data, headers=headers, timeout=self.timeout
                )
                response.raise_for_status()
                if response.status_code == 204 or not response.content:
                    return True
                return response.json()
            except requests.exceptions.RequestException as ex:
                if i < self.max_retries - 1:
                    if self.logger:
                        self.logger.warning(
                            f"Jellyfin {method} {path} failed ({ex}), retrying ({i + 1}/{self.max_retries})..."
                        )
                    time.sleep(1)
                else:
                    if self.logger:
                        self.logger.error(
                            f"Jellyfin {method} {path} failed after {self.max_retries} retries: {ex}"
                        )
        self.failed_requests += 1
        return None

    def get_server_info(self) -> Optional[MediaServerInfo]:
        data = self._request("GET", "/System/Info")
        if not isinstance(data, dict):
            return None
        return MediaServerInfo(
            server_id=str(data.get("Id") or ""),
            name=str(data.get("ServerName") or ""),
            version=str(data.get("Version") or ""),
        )

    def get_libraries(self) -> List[MediaServerLibrary]:
        if self._libraries_cache is not None:
            return self._libraries_cache
        data = self._request("GET", "/Library/VirtualFolders")
        self._libraries_unanswered = data is None
        libraries: List[MediaServerLibrary] = []
        for folder in data or []:
            collection_type = str(folder.get("CollectionType") or "").lower()
            libraries.append(
                MediaServerLibrary(
                    key=str(folder.get("ItemId") or ""),
                    title=str(folder.get("Name") or ""),
                    type=LIBRARY_TYPE_MAP.get(collection_type, collection_type),
                    locations=[str(loc) for loc in (folder.get("Locations") or [])],
                    language=str((folder.get("LibraryOptions") or {}).get("PreferredMetadataLanguage") or ""),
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

    def library_language(self, library_key: str) -> str:
        """A library with no language of its own takes the server's (asked once)."""
        own = super().library_language(library_key)
        if own:
            return own
        if self._server_language is None:
            data = self._request("GET", "/System/Configuration")
            self._server_language = str(data.get("PreferredMetadataLanguage") or "") if isinstance(data, dict) else ""
        return self._server_language

    def _library_title(self, local_id: str) -> Optional[str]:
        for library in self.get_libraries():
            if library.key == local_id:
                return library.title
        return None

    def _library_selected(self, library: MediaServerLibrary, library_keys: List[str]) -> bool:
        """Whether a caller's library_keys selection names this library (global or local key)."""
        return self.global_library_key(library.key) in library_keys or library.key in library_keys

    def _items_page(self, params: Dict[str, Any], on_page: Optional[Callable[[int], None]] = None) -> List[Dict[str, Any]]:
        """Every item of a listing, page by page. `on_page` hears how many are read so far, while more are to come."""
        items: List[Dict[str, Any]] = []
        start = 0
        while True:
            page = self._request(
                "GET",
                "/Items",
                # collapseBoxSetItems must be explicit: v12 folds box-set member movies
                # out of recursive listings by default, dropping them from the index
                params={"collapseBoxSetItems": "false", **params, "startIndex": start, "limit": PAGE_SIZE},
            )
            if not isinstance(page, dict):
                break
            batch = page.get("Items") or []
            items.extend(batch)
            start += len(batch)
            total = page.get("TotalRecordCount")
            if not batch or (isinstance(total, int) and start >= total):
                break
            if on_page:
                on_page(start)
        return items

    def _parse_item(
        self,
        data: Dict[str, Any],
        library_key: Optional[str] = None,
        library_name: Optional[str] = None,
    ) -> MediaServerItem:
        item_id = str(data.get("Id") or "")
        thumb_path = None
        if (data.get("ImageTags") or {}).get("Primary"):
            thumb_path = f"/Items/{item_id}/Images/Primary"
        path = data.get("Path")
        episode = data.get("Type") == "Episode"
        return MediaServerItem(
            item_id=item_id,
            item_type=ITEM_KIND_MAP.get(str(data.get("Type") or ""), str(data.get("Type") or "").lower()),
            title=str(data.get("Name") or ""),
            year=data.get("ProductionYear"),
            provider_ids=normalize_provider_ids(data.get("ProviderIds")),
            library_key=library_key,
            library_name=library_name,
            index=data.get("IndexNumber"),
            parent_title=data.get("SeriesName"),
            parent_id=str(data.get("SeriesId") or data.get("ParentId") or "") or None,
            show_id=(str(data.get("SeriesId") or "") or None) if episode else None,
            season_index=data.get("ParentIndexNumber") if episode else None,
            paths=[path] if path else [],
            tags=list(data.get("Tags") or []),
            added_at=data.get("DateCreated"),
            release_date=data.get("PremiereDate"),
            child_count=int(data["ChildCount"]) if data.get("ChildCount") is not None else None,
            thumb_path=thumb_path,
            original_title=str(data.get("OriginalTitle") or "").strip() or None,
            virtual=str(data.get("LocationType") or "") == "Virtual" or bool(data.get("IsVirtualItem")),
            ratings=_ratings(data),
            content_rating=str(data.get("OfficialRating") or "").strip() or None,
            native=data,
            client=self,
        )

    def get_library_items(
        self, library_key: str, item_types: Optional[List[str]] = None
    ) -> List[MediaServerItem]:
        local_id = self._local_library_id(library_key)
        include = ",".join(item_types or ["Movie", "Series"])
        return self._listings.listed(local_id, lambda: self._read_library_items(local_id, include), include)

    def _read_library_items(self, local_id: str, include: str) -> List[MediaServerItem]:
        rows = self._items_page(
            {
                "parentId": local_id,
                "recursive": "true",
                "includeItemTypes": include,
                "fields": ITEM_FIELDS,
            }
        )
        global_key = self.global_library_key(local_id)
        library_name = self._library_title(local_id)
        return [self._parse_item(row, library_key=global_key, library_name=library_name) for row in rows]

    def get_collections(self, library_key: Optional[str] = None) -> List[MediaServerItem]:
        # Jellyfin box sets are server-global; library_key is accepted for interface parity.
        # Attribute them to the Collections virtual folder so upload caching can key them.
        box_folder = next((l for l in self.get_libraries() if l.type == "boxsets"), None)
        global_key = self.global_library_key(box_folder.key if box_folder else "boxsets")
        library_name = box_folder.title if box_folder else "Collections"
        rows = self._items_page(
            {"recursive": "true", "includeItemTypes": "BoxSet", "fields": ITEM_FIELDS}
        )
        return [self._parse_item(row, library_key=global_key, library_name=library_name) for row in rows]

    def _any_user_id(self) -> Optional[str]:
        """First server user's id; box-set membership queries resolve through a user view."""
        if self._user_id_cache is None:
            users = self._request("GET", "/Users")
            if isinstance(users, list) and users:
                self._user_id_cache = str(users[0].get("Id") or "") or None
        return self._user_id_cache

    def get_collection_items(self, collection: MediaServerItem) -> List[MediaServerItem]:
        params: Dict[str, Any] = {"parentId": collection.item_id, "fields": ITEM_FIELDS}
        # Without a userId, box-set children come back empty (verified on 10.11)
        user_id = self._any_user_id()
        if user_id:
            params["userId"] = user_id
        rows = self._items_page(params)
        return [self._parse_item(row) for row in rows]

    FIELD_PARAMS = {"label": "tags", "genre": "genres", "studio": "studios", "network": "studios"}  # all three seen working on 12.0
    # A series has no network field: its networks sit among its studios (seen on 12.0), so a network is a series' studio.
    NETWORK_TYPES = "Series"

    def find_by_field(
        self, field: str, value: str, library_key: str, include_collections: bool = True
    ) -> List[MediaServerItem]:
        param = self.FIELD_PARAMS.get(field)
        if not param:
            return []
        local_id = self._local_library_id(library_key)
        global_key = self.global_library_key(local_id)
        rows = self._items_page(
            {
                "parentId": local_id,
                "recursive": "true",
                "includeItemTypes": self.NETWORK_TYPES if field == "network" else "Movie,Series",
                param: value,
                "fields": ITEM_FIELDS,
            }
        )
        items = [self._parse_item(row, library_key=global_key) for row in rows]
        if include_collections and field != "network":
            # Box sets are server-global, not per-library
            box_rows = self._items_page(
                {"recursive": "true", "includeItemTypes": "BoxSet", param: value, "fields": ITEM_FIELDS}
            )
            items.extend(self._parse_item(row) for row in box_rows)
        return items

    def collected_item_ids(self, library_key: str) -> Optional[Set[str]]:
        # Box sets are the server's: every member of every one of them.
        found: Set[str] = set()
        for collection in self.get_collections(library_key):
            found |= {str(item.item_id) for item in self.get_collection_items(collection)}
        return found

    def episode_ids_with(self, field: str, value: str, library_key: str) -> Set[str]:
        param = self.FIELD_PARAMS.get(field) if field == "label" else None
        if not param:
            return set()
        # The filter reads an episode's own tags, never its show's (seen on 12.0). Jellyfin itself copies a tag added to a show onto its episodes.
        rows = self._items_page({"parentId": self._local_library_id(library_key), "recursive": "true", "includeItemTypes": "Episode", param: value,
                                 "enableImages": "false", "enableUserData": "false"})
        return {str(row["Id"]) for row in rows if isinstance(row, dict) and row.get("Id")}

    def field_values(self, field: str, library_key: str) -> List[str]:
        if field == "episode_label":  # the tags its episodes carry themselves
            data = self._request("GET", "/Items/Filters", params={"parentId": self._local_library_id(library_key), "includeItemTypes": "Episode"})
            return [str(value) for value in (data.get("Tags") if isinstance(data, dict) else None) or [] if value]
        # Movies and series only: a show library otherwise lists what only its episodes carry
        # (their genres), which no show would ever match (seen on 12.0).
        scope = {"parentId": self._local_library_id(library_key), "includeItemTypes": self.NETWORK_TYPES if field == "network" else "Movie,Series"}
        if field in ("genre", "studio", "network"):
            data = self._request("GET", "/Genres" if field == "genre" else "/Studios", params={**scope, "enableImages": "false", "enableUserData": "false"})
            return [str(row["Name"]) for row in (data.get("Items") or [] if isinstance(data, dict) else []) if isinstance(row, dict) and row.get("Name")]
        if field in ("label", "content_rating"):
            data = self._request("GET", "/Items/Filters", params=scope)
            found = data.get("Tags" if field == "label" else "OfficialRatings") if isinstance(data, dict) else None
            return [str(value) for value in found or [] if value]
        return []

    def get_seasons(self, show: MediaServerItem) -> List[MediaServerItem]:
        data = self._request("GET", f"/Shows/{show.item_id}/Seasons")
        if not isinstance(data, dict):
            return []
        seasons = []
        for row in data.get("Items") or []:
            season = self._parse_item(row, library_key=show.library_key, library_name=show.library_name)
            season.parent_title = season.parent_title or show.title
            seasons.append(season)
        return seasons

    def get_library_seasons(self, library_key: str) -> List[MediaServerItem]:
        local_id = self._local_library_id(library_key)
        rows = self._items_page(
            {
                "parentId": local_id,
                "recursive": "true",
                "includeItemTypes": "Season",
                "fields": f"{ITEM_FIELDS},ChildCount",
            }
        )
        global_key = self.global_library_key(local_id)
        library_name = self._library_title(local_id)
        return [self._parse_item(row, library_key=global_key, library_name=library_name) for row in rows]

    def get_library_episodes(self, library_key: str) -> List[MediaServerItem]:
        """Every episode with a file (a placeholder for a missing or unaired one has no card to badge)."""
        local_id = self._local_library_id(library_key)
        rows = self._items_page({"parentId": local_id, "recursive": "true", "includeItemTypes": "Episode", "fields": EPISODE_FIELDS,
                                 "enableUserData": "false", "enableImageTypes": "Primary"})
        global_key = self.global_library_key(local_id)
        library_name = self._library_title(local_id)
        episodes = [self._parse_item(row, library_key=global_key, library_name=library_name) for row in rows]
        return [episode for episode in episodes if not episode.virtual]

    def find_episode(self, show: MediaServerItem, season_index: int, index: int) -> Optional[MediaServerItem]:
        rows = self._items_page({"parentId": show.item_id, "recursive": "true", "includeItemTypes": "Episode", "fields": EPISODE_FIELDS,
                                 "parentIndexNumber": season_index, "enableUserData": "false", "enableImageTypes": "Primary"})
        found = [self._parse_item(row, library_key=show.library_key, library_name=show.library_name) for row in rows]
        return next((e for e in found if e.season_index == season_index and e.index == index and not e.virtual), None)

    def get_episodes(self, show: MediaServerItem) -> List[MediaServerItem]:
        rows = self._items_page({"parentId": show.item_id, "recursive": "true", "includeItemTypes": "Episode", "fields": EPISODE_FIELDS,
                                 "enableUserData": "false", "enableImageTypes": "Primary"})
        episodes = [self._parse_item(row, library_key=show.library_key, library_name=show.library_name) for row in rows]
        return [episode for episode in episodes if not episode.virtual]

    def poster_image_size(self, item: MediaServerItem) -> Optional[int]:
        """Jellyfin stores an uploaded image byte for byte and lists its size, so a size that
        matches the placed file identifies our upload."""
        infos = self._request("GET", f"/Items/{item.item_id}/Images")
        if not isinstance(infos, list):
            return None
        for info in infos:
            if isinstance(info, dict) and info.get("ImageType") == "Primary":
                try:
                    return int(info.get("Size"))
                except (TypeError, ValueError):
                    return None
        return None

    def get_item(self, item_id: str) -> Optional[MediaServerItem]:
        rows = self._items_page({"ids": item_id, "fields": ITEM_FIELDS})
        return self._parse_item(rows[0]) if rows else None

    def find_by_provider_ids(
        self,
        provider_ids: Dict[str, str],
        media_type: str,
        library_keys: Optional[List[str]] = None,
        title: Optional[str] = None,
        year: Optional[int] = None,
    ) -> List[MediaServerItem]:
        wanted = {k.lower(): str(v) for k, v in (provider_ids or {}).items() if v}
        kinds = MEDIA_TYPE_TO_ITEM_KINDS.get((media_type or "").lower(), ["Movie", "Series"])

        if kinds == ["BoxSet"]:
            if not title:
                return []
            rows = self._items_page(
                {
                    "recursive": "true",
                    "includeItemTypes": "BoxSet",
                    "searchTerm": title,
                    "fields": ITEM_FIELDS,
                }
            )
            lowered = title.strip().lower()
            return [self._parse_item(r) for r in rows if str(r.get("Name") or "").strip().lower() == lowered]

        # Pass 1: title search, then match provider ids client-side
        # (Jellyfin removed anyProviderIdEquals in 10.9 — no server-side id lookup exists)
        if title and wanted:
            title_params = {
                "recursive": "true",
                "includeItemTypes": ",".join(kinds),
                "searchTerm": title,
                "fields": ITEM_FIELDS,
            }
            if library_keys:
                # Scope per library so results carry attribution (Jellyfin items lack library fields)
                results: List[MediaServerItem] = []
                for library in self.get_libraries():
                    if not self._library_selected(library, library_keys):
                        continue
                    global_key = self.global_library_key(library.key)
                    rows = self._items_page({**title_params, "parentId": library.key})
                    results.extend(
                        self._parse_item(r, library_key=global_key, library_name=library.title)
                        for r in rows
                        if provider_ids_match(wanted, normalize_provider_ids(r.get("ProviderIds")))
                    )
                if results:
                    return results
            else:
                rows = self._items_page(title_params)
                matches = [
                    r for r in rows if provider_ids_match(wanted, normalize_provider_ids(r.get("ProviderIds")))
                ]
                if matches:
                    return [self._parse_item(r) for r in matches]

        # Pass 2: walk candidate libraries filtered to items that have the id type at all
        if not wanted:
            return []
        id_filter: Dict[str, Any] = {}
        if "tmdb" in wanted:
            id_filter["hasTmdbId"] = "true"
        elif "tvdb" in wanted:
            id_filter["hasTvdbId"] = "true"
        elif "imdb" in wanted:
            id_filter["hasImdbId"] = "true"

        wanted_type = "movie" if kinds == ["Movie"] else "show"
        results: List[MediaServerItem] = []
        for library in self.get_libraries():
            if library.type != wanted_type:
                continue
            if library_keys and not self._library_selected(library, library_keys):
                continue
            global_key = self.global_library_key(library.key)
            rows = self._items_page(
                {
                    "parentId": library.key,
                    "recursive": "true",
                    "includeItemTypes": ",".join(kinds),
                    "fields": ITEM_FIELDS,
                    **id_filter,
                }
            )
            for row in rows:
                if provider_ids_match(wanted, normalize_provider_ids(row.get("ProviderIds"))):
                    results.append(self._parse_item(row, library_key=global_key, library_name=library.title))
        return results

    def find_by_title(
        self,
        title: str,
        media_type: Optional[str] = None,
        library_keys: Optional[List[str]] = None,
    ) -> List[MediaServerItem]:
        kinds = MEDIA_TYPE_TO_ITEM_KINDS.get((media_type or "").lower(), ["Movie", "Series"])
        params = {
            "recursive": "true",
            "includeItemTypes": ",".join(kinds),
            "searchTerm": title,
            "fields": ITEM_FIELDS,
        }
        if not library_keys:
            return [self._parse_item(row) for row in self._items_page(params)]
        results: List[MediaServerItem] = []
        for library in self.get_libraries():
            if not self._library_selected(library, library_keys):
                continue
            global_key = self.global_library_key(library.key)
            rows = self._items_page({**params, "parentId": library.key})
            results.extend(
                self._parse_item(row, library_key=global_key, library_name=library.title) for row in rows
            )
        return results

    def search(
        self,
        query: str,
        media_types: Optional[List[str]] = None,
        limit: int = 30,
    ) -> List[MediaServerItem]:
        kinds: List[str] = []
        for media_type in media_types or TITLE_TYPES:
            for kind in MEDIA_TYPE_TO_ITEM_KINDS.get(media_type.lower(), []):
                if kind not in kinds:
                    kinds.append(kind)
        rows = self._items_page(
            {
                "recursive": "true",
                "includeItemTypes": ",".join(kinds),
                "searchTerm": query,
                "fields": ITEM_FIELDS,
                "limit": max(1, limit),
            }
        )
        return [self._parse_item(row) for row in rows[:limit]]

    def upload_image(self, item: MediaServerItem, kind: str, filepath: str) -> bool:
        image_type = IMAGE_TYPE_MAP.get(kind)
        if not image_type:
            if self.logger:
                self.logger.warning(f"Jellyfin does not support '{kind}' images, skipping {item.title}")
            return False
        try:
            raw = Path(filepath).read_bytes()
        except OSError as ex:
            if self.logger:
                self.logger.error(f"Cannot read {filepath}: {ex}")
            return False
        content_type = CONTENT_TYPES.get(Path(filepath).suffix.lower(), "image/jpeg")
        # Body must be base64 text: the server wraps Request.Body in FromBase64Transform
        result = self._request(
            "POST",
            f"/Items/{item.item_id}/Images/{image_type}",
            data=base64.b64encode(raw),
            headers={"Content-Type": content_type},
        )
        return result is not None

    def _delete_images(self, item: MediaServerItem, kind: str) -> bool:
        """Delete the item's images of one kind (every backdrop, since Jellyfin keeps several)."""
        image_type = IMAGE_TYPE_MAP.get(kind)
        if not image_type:
            return False
        if image_type == "Backdrop":
            fresh = self.get_item(item.item_id)
            native = fresh.native if fresh is not None and isinstance(fresh.native, dict) else {}
            for index in reversed(range(len(native.get("BackdropImageTags") or []))):
                if self._request("DELETE", f"/Items/{item.item_id}/Images/Backdrop/{index}") is None:
                    return False
            return True
        return self._request("DELETE", f"/Items/{item.item_id}/Images/{image_type}") is not None

    def reset_images(self, item: MediaServerItem, kinds: List[str], *, unlocked: bool = False,
                     already: Optional[Set[str]] = None) -> Dict[str, bool]:
        """Delete the item's images of each kind, then ask the server once to fetch fresh ones
        from its metadata providers (an image refresh fills in whatever is missing). squareart
        has no Jellyfin equivalent."""
        deleted = {kind: self._delete_images(item, kind) for kind in kinds}
        if not any(deleted.values()):
            return deleted
        refreshed = self._request(
            "POST",
            f"/Items/{item.item_id}/Refresh",
            params={"metadataRefreshMode": "Default", "imageRefreshMode": "FullRefresh",
                    "replaceAllImages": "false", "replaceAllMetadata": "false"},
        ) is not None
        return {kind: ok and refreshed for kind, ok in deleted.items()}

    def reset_image(self, item: MediaServerItem, kind: str) -> bool:
        return self.reset_images(item, [kind]).get(kind, False)

    def reset_poster(self, item: MediaServerItem) -> bool:
        return self.reset_image(item, IMAGE_KIND_POSTER)

    # ── media details (resolution, HDR, audio) for the overlays ──
    MEDIA_FIELDS = "MediaStreams,Path"

    def _language_codes(self) -> Dict[str, str]:
        """Three-letter language code → the two-letter one, from the server's own table (asked once)."""
        if self._language_cache is None:
            rows = self._request("GET", "/Localization/Cultures")
            if not isinstance(rows, list):
                return {}  # no answer: asked again next time
            self._language_cache = {
                str(three).lower(): str(row.get("TwoLetterISOLanguageName")).lower().split("-")[0]  # "zh-tw" is zh: the language, not the region
                for row in rows if isinstance(row, dict) and row.get("TwoLetterISOLanguageName")
                for three in [row.get("ThreeLetterISOLanguageName"), *(row.get("ThreeLetterISOLanguageNames") or [])] if three
            }
        return self._language_cache

    @staticmethod
    def _media_file(data: Dict[str, Any], languages: Optional[Dict[str, str]] = None) -> Optional[Dict[str, Any]]:
        """One movie's or episode's file, from the item's streams. Jellyfin reports a frame size
        rather than a resolution name, and a video range rather than HDR flags. `languages`
        turns its three-letter language codes into two-letter ones."""
        from services.overlays.media import frame_resolution

        def number(value: Any) -> float:
            try:
                return float(value)
            except (TypeError, ValueError):
                return 0.0

        def spoken(kind: str) -> List[str]:
            found: List[str] = []
            for st in streams:
                code = str(st.get("Language") or "").lower() if st.get("Type") == kind else ""
                code = (languages or {}).get(code, code)
                if code and code not in found:
                    found.append(code)
            return found

        def aspect() -> float:
            ratio = str((video or {}).get("AspectRatio") or "")
            across, _, down = ratio.partition(":")
            if number(across) and number(down):
                return round(number(across) / number(down), 2)
            width, height = number((video or {}).get("Width")), number((video or {}).get("Height"))
            return round(width / height, 2) if width and height else 0.0

        streams = [st for st in (data.get("MediaStreams") or []) if isinstance(st, dict)]
        video = next((st for st in streams if st.get("Type") == "Video"), None)
        if video is None and not data.get("Path"):
            return None
        range_type = str((video or {}).get("VideoRangeType") or "")
        dovi = range_type.upper().startswith("DOVI")
        titles: List[str] = []
        for st in streams:
            if st.get("Type") != "Audio":
                continue
            # The display title, plus the codec and profile as the file-name patterns expect them ("EAC3", "DTS-HD MA").
            titles += [str(t) for t in (st.get("DisplayTitle"), " ".join(str(v) for v in (str(st.get("Codec") or "").upper(), st.get("Profile")) if v)) if t]
        return {
            "resolution": frame_resolution((video or {}).get("Width"), (video or {}).get("Height")),
            "hdr": dovi or str((video or {}).get("VideoRange") or "").upper() == "HDR" or range_type.upper() not in ("", "SDR", "UNKNOWN"),
            "dovi": dovi,
            "path": str(data.get("Path") or ""),
            "audio_titles": titles,
            "video_codec": str((video or {}).get("Codec") or "").lower(),
            "channels": max([number(st.get("Channels")) for st in streams if st.get("Type") == "Audio"] + [0.0]),
            "aspect": aspect(),
            "minutes": number(data.get("RunTimeTicks")) / 600_000_000,
            "bitrate": sum(number(st.get("BitRate")) for st in streams if st.get("Type") in ("Video", "Audio")) / 1_000_000,  # Mbps
            "width": number((video or {}).get("Width")),
            "height": number((video or {}).get("Height")),
            "audio_languages": spoken("Audio"),
            "subtitle_languages": spoken("Subtitle"),
        }

    def library_media(self, library_key: str, on_page: Optional[Callable[[int], None]] = None) -> Dict[str, List[Dict[str, Any]]]:
        """One listing with streams per library: its movies and its episodes (each episode
        under its own id, its show's and its season's)."""
        local_id = self._local_library_id(library_key)
        rows = self._items_page({"parentId": local_id, "recursive": "true", "includeItemTypes": "Movie,Episode", "fields": self.MEDIA_FIELDS,
                                 "enableUserData": "false", "enableImages": "false"}, on_page)
        out: Dict[str, List[Dict[str, Any]]] = {}
        for row in rows:
            entry = self._media_file(row, self._language_codes())
            if entry is None or row.get("LocationType") == "Virtual":
                continue
            owners = [row.get("Id")] if row.get("Type") == "Movie" else [row.get("SeriesId"), row.get("SeasonId"), row.get("Id")]
            for owner in owners:
                if owner:
                    out.setdefault(str(owner), []).append(entry)
        return out

    def item_media(self, item: MediaServerItem) -> List[Dict[str, Any]]:
        if not item.item_id:
            return []
        if item.item_type in ("movie", "episode"):
            params: Dict[str, Any] = {"ids": item.item_id}
        elif item.item_type in ("show", "season"):
            params = {"parentId": item.item_id, "recursive": "true", "includeItemTypes": "Episode"}
        else:
            return []
        rows = self._items_page({**params, "fields": self.MEDIA_FIELDS, "enableUserData": "false", "enableImages": "false"})
        return [entry for row in rows if row.get("LocationType") != "Virtual" for entry in [self._media_file(row, self._language_codes())] if entry is not None]

    def _download(self, url: str) -> Optional[bytes]:
        try:
            resp = requests.get(url, timeout=self.timeout)  # the provider's address, not the server: no API key sent
            resp.raise_for_status()
        except requests.exceptions.RequestException as ex:
            if self.logger:
                self.logger.debug(f"Could not download a provider poster ({ex})")
            return None
        return resp.content or None

    def server_poster(self, item: MediaServerItem, ref: str = "", frame: bool = False) -> Optional[Tuple[str, bytes]]:
        """Jellyfin holds one poster per item, so an upload replaces it. Its clean source is the
        provider poster it would download itself: the address `ref` names while that still
        works, else the first one its providers list for the item. A frame it grabbed from the
        video is never the source, `frame` or not: an upload replaces it, so it cannot be read again."""
        if ref:
            raw = self._download(ref)
            if raw:
                return ref, raw
        data = self._request("GET", f"/Items/{item.item_id}/RemoteImages", params={"type": "Primary"})
        images = data.get("Images") if isinstance(data, dict) else None
        for image in images or []:
            url = str(image.get("Url") or "") if isinstance(image, dict) else ""
            if url and url != ref:
                raw = self._download(url)
                if raw:
                    return url, raw
                break  # the provider is unreachable: one failed download is enough to know
        return None

    def run_scheduled_task(self, key: str) -> bool:
        """Start a server scheduled task by its key (e.g. 'DeleteCacheFiles', the cache
        cleaner). True when the server accepted the request."""
        tasks = self._request("GET", "/ScheduledTasks")
        if not isinstance(tasks, list):
            return False
        task_id = next((t.get("Id") for t in tasks if isinstance(t, dict) and t.get("Key") == key), None)
        if not task_id:
            return False
        return self._request("POST", f"/ScheduledTasks/Running/{task_id}") is not None

    def image_url(self, item: MediaServerItem, max_width: Optional[int] = None) -> Optional[str]:
        if not item.thumb_path:
            return None
        if max_width:
            return f"{item.thumb_path}?maxWidth={max_width}"
        return item.thumb_path
