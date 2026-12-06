import traceback
from abc import ABC, abstractmethod
from typing import Any, Callable, Dict, FrozenSet, List, Optional, Set, Tuple

from util.media_server.types import (
    MediaServerInfo,
    MediaServerItem,
    MediaServerLibrary,
)


class MediaServerClient(ABC):
    """Provider-agnostic client for a media server (Plex, Jellyfin, Tofa)."""

    server_type: str = ""
    capabilities: FrozenSet[str] = frozenset()
    card_crop: int = 0  # px of a 1920x1080 episode card the server's episode list cuts off each side

    def __init__(self) -> None:
        self.connect_status = False
        self.server_id: Optional[str] = None
        self.server_name: Optional[str] = None
        self.server_version: Optional[str] = None
        self.instance_name: Optional[str] = None  # user-configured name, set by callers for log labels
        self._library_languages: Dict[str, str] = {}

    def supports(self, capability: str) -> bool:
        return capability in self.capabilities

    def global_library_key(self, library_id: Any) -> str:
        """Server-scoped stable library key, matching the existing '<machineId>:<sectionKey>' convention."""
        return f"{self.server_id}:{library_id}"

    def _local_library_id(self, library_key: str) -> str:
        """Strip this server's prefix from a global library key; local keys pass through."""
        prefix = f"{self.server_id}:"
        if library_key.startswith(prefix):
            return library_key[len(prefix):]
        return library_key

    @abstractmethod
    def get_server_info(self) -> Optional[MediaServerInfo]:
        ...

    @abstractmethod
    def get_libraries(self) -> List[MediaServerLibrary]:
        ...

    def require_libraries(self) -> List[MediaServerLibrary]:
        """The libraries, raising when the server did not answer for them."""
        return self.get_libraries()

    def library_language(self, library_key: str) -> str:
        """The language a library's metadata is in (en, en-US), '' when the server does not say."""
        local_id = self._local_library_id(str(library_key))
        if local_id not in self._library_languages:
            self._library_languages[local_id] = next((library.language for library in self.get_libraries() if library.key == local_id), "")
        return self._library_languages[local_id]

    @abstractmethod
    def get_library_items(
        self, library_key: str, item_types: Optional[List[str]] = None
    ) -> List[MediaServerItem]:
        """All movies/shows in a library, with provider ids and file paths."""
        ...

    @abstractmethod
    def get_collections(self, library_key: Optional[str] = None) -> List[MediaServerItem]:
        """Collections, per-library where the server supports it (Jellyfin box sets are server-global)."""
        ...

    @abstractmethod
    def get_seasons(self, show: MediaServerItem) -> List[MediaServerItem]:
        ...

    @abstractmethod
    def get_library_seasons(self, library_key: str) -> List[MediaServerItem]:
        """Every season in a show library in one call (group by parent_id); avoids per-show fetches."""
        ...

    def get_library_episodes(self, library_key: str) -> List[MediaServerItem]:
        """Every episode in a show library in one listing, each with its show's id (`show_id`),
        its season number (`season_index`) and its own number (`index`). Nothing by default."""
        return []

    def find_episode(self, show: MediaServerItem, season_index: int, index: int) -> Optional[MediaServerItem]:
        """One episode of a show by its season and episode number; None when the show has none."""
        return None

    def get_episodes(self, show: MediaServerItem) -> List[MediaServerItem]:
        """Every episode of one show that has a file, in one listing. Nothing by default."""
        return []

    def get_item(self, item_id: str) -> Optional[MediaServerItem]:
        """One item by its server id (e.g. a webhook rating key); None when missing/unsupported."""
        return None

    def item_is_loading(self, item_id: str) -> bool:
        """The server is still loading this new item's details (Plex), so get_item() must wait.
        Answered from a library listing, which is safe to ask at any time."""
        return False

    @abstractmethod
    def get_collection_items(self, collection: MediaServerItem) -> List[MediaServerItem]:
        """Member items of a collection/box set."""
        ...

    @abstractmethod
    def find_by_field(
        self, field: str, value: str, library_key: str, include_collections: bool = True
    ) -> List[MediaServerItem]:
        """Items in a library carrying a label/tag ("label"), genre ("genre"), studio ("studio")
        or, for shows, network ("network"); optionally also collections carrying it (border rules)."""
        ...

    @abstractmethod
    def find_by_provider_ids(
        self,
        provider_ids: Dict[str, str],
        media_type: str,
        library_keys: Optional[List[str]] = None,
        title: Optional[str] = None,
        year: Optional[int] = None,
    ) -> List[MediaServerItem]:
        """Targeted lookup by tmdb/tvdb/imdb id (webhook path); title/year help servers without id search."""
        ...

    @abstractmethod
    def find_by_title(
        self,
        title: str,
        media_type: Optional[str] = None,
        library_keys: Optional[List[str]] = None,
    ) -> List[MediaServerItem]:
        """Title search WITHOUT id confirmation (legacy-agent fallback); caller vets the results."""
        ...

    @abstractmethod
    def search(
        self,
        query: str,
        media_types: Optional[List[str]] = None,
        limit: int = 30,
    ) -> List[MediaServerItem]:
        ...

    def takes_image(self, item: MediaServerItem, kind: str) -> bool:
        """Does the server hold an image of this kind for this item at all? (A Tofa collection
        has no logo.) Square art goes by its capability instead. Every kind by default."""
        return True

    @abstractmethod
    def upload_image(self, item: MediaServerItem, kind: str, filepath: str) -> bool:
        ...

    @abstractmethod
    def image_url(self, item: MediaServerItem, max_width: Optional[int] = None) -> Optional[str]:
        """Server-relative image path for backend proxying, or None."""
        ...

    def field_values(self, field: str, library_key: str) -> List[str]:
        """The values a library has to pick from for "label", "genre", "studio", "network",
        "content_rating" or "edition", or the labels its episodes carry themselves
        ("episode_label"); empty where the server has no such list."""
        return []

    def collected_item_ids(self, library_key: str) -> Optional[Set[str]]:
        """The ids of a library's movies or shows that are in any collection; None where the
        server cannot say."""
        return None

    def label_counts(self, library_key: str, episodes: bool = False) -> Optional[Dict[str, int]]:
        """How many of a library's movies or shows (with `episodes`, of a show library's episodes)
        carry each label, where the server's own label list (field_values) holds more than
        theirs. None = that list is exact as it is."""
        return None

    def episode_ids_with(self, field: str, value: str, library_key: str) -> Set[str]:
        """Ids of a show library's episodes that carry this label (a Jellyfin tag) THEMSELVES,
        whatever their show carries. Nothing by default."""
        return set()

    def labeled_item_ids(self, library_key: str, label: str) -> Set[str]:
        """Ids of the library's items carrying a label; empty by default."""
        return set()

    def selected_poster_key(self, item: MediaServerItem) -> str:
        """Key of the poster the server shows for the item ('upload://posters/<sha1>' for an
        upload); '' when it can't tell. No-op by default."""
        return ""

    def fill_thumb_locks(self, items: List[MediaServerItem]) -> None:
        """Set `thumb_locked` on these items where the server tracks a locked poster field
        (Plex); a few batched requests instead of one per item. No-op by default."""
        return None

    def poster_image_size(self, item: MediaServerItem) -> Optional[int]:
        """Byte size of the poster the server stores for the item, where the server can say;
        None otherwise. Lets an upload be recognised without a record of it."""
        return None

    def remove_label(self, item: MediaServerItem, label: str) -> bool:
        """Remove a label/tag from an item; True only if it was present and removed. No-op by default."""
        return False

    def selected_image_key(self, item: MediaServerItem, kind: str) -> str:
        """The key of the image the server shows for `kind` ('' when it cannot say)."""
        return ""

    def reset_poster(self, item: MediaServerItem) -> bool:
        """Put the server's own (metadata-provider) poster back on the item, discarding any
        uploaded one. No-op by default."""
        return False

    def reset_image(self, item: MediaServerItem, kind: str) -> bool:
        """Put one image kind (poster/background/logo/squareart) back to the server's own. No-op by default."""
        return False

    def reset_images(self, item: MediaServerItem, kinds: List[str], *, unlocked: bool = False,
                     already: Optional[Set[str]] = None) -> Dict[str, bool]:
        """Put several image kinds of one item back to the server's own: {kind: done}. `unlocked`
        says unlock_images already ran for the item. A server that can tell the item already
        shows its own image of a kind leaves it and adds the kind to `already`."""
        return {kind: self.reset_image(item, kind) for kind in kinds}

    def unlock_images(self, items: List[MediaServerItem], kinds: List[str]) -> Set[str]:
        """Unlock these image kinds on many items at once, where the server locks a chosen image.
        Returns the ids of the items it could not unlock. Nothing to unlock by default."""
        return set()

    def library_media(self, library_key: str, on_page: Optional[Callable[[int], None]] = None) -> Dict[str, List[Dict[str, Any]]]:
        """Item id → the media files behind it (resolution, HDR, Dolby Vision, path, audio track
        titles: see services/overlays/media.py), for every movie, show, season and episode of a
        library. A show's and a season's files are their episodes'. A long listing comes in
        pages: `on_page` hears how many movies or episodes are read so far, while more are to
        come. Nothing by default."""
        return {}

    def item_media(self, item: MediaServerItem) -> List[Dict[str, Any]]:
        """The media files behind one movie, show, season or episode (as library_media gives them)."""
        return []

    def server_poster(self, item: MediaServerItem, ref: str = "", frame: bool = False) -> Optional[Tuple[str, bytes]]:
        """The server's own clean poster for an item, as (reference, image bytes): the poster
        `ref` names when the server still has it, else the server's current pick. None when
        the server has none to give. With `frame`, an item that has nothing else gives the
        frame the server cut from the video. Not supported by default."""
        return None

    def is_video_frame(self, ref: str) -> bool:
        """Does `ref` name a frame the server cut from the video? That is what a server shows
        for an item no provider has an image of. None is by default."""
        return False

    def restore_server_poster(self, item: MediaServerItem, ref: str = "") -> bool:
        """Show the server's own poster again (the one `ref` names, where the server keeps
        several), discarding the uploaded one."""
        return self.reset_poster(item)


_app_version_cache: Optional[str] = None


def _default_app_version() -> str:
    """App version for client identification headers; lazy to avoid a main import cycle,
    cached because get_app_version shells out to git."""
    global _app_version_cache
    if _app_version_cache is None:
        try:
            from main import get_app_version

            _app_version_cache = get_app_version()
        except Exception:
            _app_version_cache = ""
    return _app_version_cache


def create_media_server_client(
    instance: Dict[str, Any],
    logger: Any = None,
    app_version: str = "",
    timeout: Optional[int] = None,
    raise_on_error: bool = False,
) -> Optional[MediaServerClient]:
    """Create a connected media server client from an instance config dict.

    Returns None on any failure by default; with raise_on_error=True the underlying
    exception propagates instead (callers that report per-instance error text)."""
    from util.media_server.instances import instance_type

    server_type = instance_type(instance)
    url = (instance.get("url") or "").strip()
    api_key = (instance.get("api_key") or "").strip()
    if not url or not api_key:
        if raise_on_error:
            raise ValueError("missing url or api key")
        return None
    try:
        if server_type == "jellyfin":
            from util.media_server.jellyfin import JellyfinClient

            client = JellyfinClient(
                url, api_key, logger=logger, app_version=app_version or _default_app_version()
            )
        elif server_type == "tofa":
            from util.media_server.tofa import TofaClient

            client = TofaClient(
                url, api_key, logger=logger, app_version=app_version or _default_app_version()
            )
        elif server_type == "plex":
            from util.media_server.plex import PlexClient

            client = PlexClient(url, api_key, logger=logger, timeout=timeout)
        else:
            if logger:
                logger.error(f"Unknown media server type: {server_type}")
            if raise_on_error:
                raise ValueError(f"unknown media server type: {server_type}")
            return None
        if not client.connect_status:
            if raise_on_error:
                raise RuntimeError("connection failed")
            return None
        client.instance_name = str(instance.get("name") or "").strip() or None
        return client
    except Exception as e:
        if raise_on_error:
            raise
        if logger:
            logger.error(f"Failed to create {server_type} client: {e}\n{traceback.format_exc()}")
        return None
