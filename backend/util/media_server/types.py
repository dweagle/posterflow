from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

# Image kinds (provider-agnostic); map to native upload methods per server
IMAGE_KIND_POSTER = "poster"
IMAGE_KIND_LOGO = "logo"
IMAGE_KIND_BACKGROUND = "background"
IMAGE_KIND_SQUAREART = "squareart"
# An episode's card, as the tools name it. On the server it is the episode's poster image.
IMAGE_KIND_CARD = "card"

# Optional capabilities a server may support
CAP_SQUAREART = "squareart"
CAP_EDITIONS = "editions"
CAP_LABELS = "labels"
CAP_SMART_COLLECTIONS = "smart_collections"
CAP_PER_LIBRARY_COLLECTIONS = "per_library_collections"
# One image per item, tagged in the server's listings with a new tag for every upload
CAP_TAGGED_IMAGES = "tagged_images"

# Every media server type and its display name
SERVER_TYPE_LABELS = {"plex": "Plex", "jellyfin": "Jellyfin", "tofa": "Tofa"}
SERVER_TYPES = tuple(SERVER_TYPE_LABELS)

# What each server type can do. A client reads its own row.
SERVER_CAPABILITIES = {
    "plex": frozenset({CAP_SQUAREART, CAP_EDITIONS, CAP_LABELS, CAP_SMART_COLLECTIONS, CAP_PER_LIBRARY_COLLECTIONS}),
    "jellyfin": frozenset({CAP_TAGGED_IMAGES}),
    "tofa": frozenset({CAP_TAGGED_IMAGES}),  # an edition is a file of its title
}


def servers_with(capability: str) -> Tuple[str, ...]:
    return tuple(server_type for server_type in SERVER_TYPES if capability in SERVER_CAPABILITIES[server_type])


def servers_without(capability: str) -> Tuple[str, ...]:
    return tuple(server_type for server_type in SERVER_TYPES if capability not in SERVER_CAPABILITIES[server_type])


@dataclass
class MediaServerInfo:
    server_id: str
    name: str
    version: str


@dataclass
class MediaServerLibrary:
    key: str
    title: str
    type: str  # "movie" | "show" | other native types
    locations: List[str] = field(default_factory=list)  # library root folders (flat-layout detection)
    language: str = ""  # the language its metadata is in, as the server writes it (en, en-US); '' = the server does not say


@dataclass(slots=True)  # no field table per record: a job holds tens of thousands of these at once
class MediaServerItem:
    item_id: str
    item_type: str  # "movie" | "show" | "season" | "episode" | "collection"
    title: str
    year: Optional[int] = None
    provider_ids: Dict[str, str] = field(default_factory=dict)  # keys: tmdb, tvdb, imdb
    library_key: Optional[str] = None  # "<server_id>:<library_id>"
    library_name: Optional[str] = None
    index: Optional[int] = None  # season number; an episode's number in its season
    parent_title: Optional[str] = None
    parent_id: Optional[str] = None
    show_id: Optional[str] = None  # episodes: the show's id
    show_guid: Optional[str] = None  # episodes: the show's Plex guid (its bundle holds the episode's images)
    season_index: Optional[int] = None  # episodes: the season number (0 = Specials)
    edition_title: Optional[str] = None
    paths: List[str] = field(default_factory=list)
    tags: List[str] = field(default_factory=list)
    added_at: Optional[str] = None
    release_date: Optional[str] = None
    child_count: Optional[int] = None  # episode count for seasons; None = unknown
    smart: bool = False  # Plex smart collections; always False elsewhere
    thumb_path: Optional[str] = None  # server-relative image path for proxying
    thumb_locked: Optional[bool] = None  # Plex: the poster field is locked (a chosen or uploaded poster); None = unknown
    original_title: Optional[str] = None  # the agent's original title (Plex 'Seven' vs original 'Se7en')
    virtual: bool = False  # Jellyfin placeholder for unaired/missing episodes; nothing on disk
    ratings: Dict[str, float] = field(default_factory=dict)  # audience / critic / user, 0-10 (whatever the server holds)
    guid: Optional[str] = None  # Plex guid as the server reports it (plex://… or a legacy agent string); bundle folders hash it
    parent_guid: Optional[str] = None  # seasons: the show's guid
    content_rating: Optional[str] = None  # the age rating as the server shows it (R, TV-14, gb/15); None = unrated
    loading: bool = False  # Plex: a new item whose details are still loading; fetching or changing it now damages them
    image_tag: Optional[str] = None  # Tofa: the listing's tag for the image shown ('tofa:<image path>', '' = none); None where the listing has no tag
    native: Any = field(default=None, repr=False)
    client: Any = field(default=None, repr=False)  # owning MediaServerClient (multi-instance indexes)


def provider_ids_match(wanted: Dict[str, str], item_ids: Dict[str, str]) -> bool:
    """True when any shared provider id agrees (mirrors Plex one-guid-at-a-time search)."""
    for key, value in wanted.items():
        if not value:
            continue
        item_value = item_ids.get(key)
        if item_value and str(item_value) == str(value):
            return True
    return False


def provider_ids_conflict(wanted: Dict[str, str], item_ids: Dict[str, str]) -> bool:
    """True when the item has an id from a wanted provider and none of them agree: it is another title."""
    pairs = [
        (str(value).strip().casefold(), str(item_ids[key]).strip().casefold())
        for key, value in wanted.items() if value and item_ids.get(key)
    ]
    return bool(pairs) and all(ours != theirs for ours, theirs in pairs)


# Id-less items named per library warning at warning level; the rest go to debug.
IDLESS_DETAIL_LIMIT = 15


def idless_item_label(item: MediaServerItem) -> str:
    """'Title (Year) — why', read from the guid the server reports, for an item with no provider id."""
    name = f"{item.title} ({item.year})" if item.year else str(item.title)
    guid = str(item.guid or "").strip()
    if guid.startswith("local://"):
        return f"{name} — not matched in Plex ({guid})"
    if guid.startswith("plex://"):
        return f"{name} — matched in Plex without a TMDB/TVDB/IMDb id ({guid})"
    if guid:
        return f"{name} — legacy agent guid {guid}"
    return name
