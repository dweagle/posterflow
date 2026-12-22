"""What the Asset Upload routes answer with."""

from typing import Dict, List, Literal

from pydantic import BaseModel, ConfigDict, with_config
from typing_extensions import NotRequired, TypedDict

from api.settings import SavedLibraryConfig
from models.job import JobStatus
from util.media_types import LIBRARY_TYPES

# Rows the routes build as plain dicts. A key one leaves out stays left out, and a key no model names is refused
_AS_BUILT = ConfigDict(extra="forbid")


class AssetUploadStarted(BaseModel):
    """An upload job put in the queue."""

    success: Literal[True]
    job_id: int
    message: str
    status: JobStatus


@with_config(_AS_BUILT)
class ServerSearchItem(TypedDict):
    """A title a media server found, with what a single upload needs to find it again."""

    media_type: str  # the kind as the server's client names it
    title: str
    year: int | None
    tmdb_id: int | None
    tvdb_id: int | None
    imdb_id: str | None
    plex_rating_key: str | None  # the title's id on its server, whichever server that is
    plex_instance: str
    library_name: str
    thumb_url: str | None


@with_config(_AS_BUILT)
class ServerSearchResults(TypedDict):
    query: str
    count: int
    items: List[ServerSearchItem]
    error: NotRequired[str]  # why no server could be asked


class WebhookToken(BaseModel):
    token: str
    password_set: bool  # with a password set, a webhook address has to carry the token


class WebhookTokenReplaced(WebhookToken):
    success: Literal[True]


class WebhookUploadSettings(BaseModel):
    enabled: bool
    remove_overlay_label: bool
    artwork: bool
    cards: bool
    rename_then_upload: bool
    adopt_existing_processed: bool
    retry_attempts: int
    retry_delay_seconds: int
    upload_delay_ms: int


class WebhookUploadSettingsSaved(WebhookUploadSettings):
    success: Literal[True]


class ManualUploadSettings(BaseModel):
    """The options a run started from the page goes by. The artwork and card switches are the workflow's too."""

    dry_run: bool
    reapply: bool
    remove_overlay_label: bool
    sync_before_upload: bool
    rename_before_upload: bool
    border_before_upload: bool
    upload_delay_ms: int
    upload_artwork: bool
    upload_cards: bool


class ManualUploadSettingsSaved(ManualUploadSettings):
    success: Literal[True]


class UploadLibraryOverride(BaseModel):
    """The page's own pick of libraries, beside the shared one it stands in for when enabled."""

    enabled: bool
    configs: List[SavedLibraryConfig]
    global_configs: List[SavedLibraryConfig]


class UploadLibraryOverrideSaved(UploadLibraryOverride):
    success: Literal[True]


class UnknownInstanceToken(BaseModel):
    """A webhook address naming a Radarr or Sonarr instance that is not set up here."""

    count: int
    source: str
    last_seen: str


class WebhookStats(BaseModel):
    """What became of the webhooks received since the last reset."""

    received: int
    queued: int
    duplicates: int
    joined: int  # later episodes of a season, handed to the job already on it
    skipped_test: int
    skipped_ignored: int  # events that never mean new media, such as a play or a rename
    skipped_cached: int
    skipped_no_asset: int
    rejected_disabled: int
    parse_errors: int
    internal_errors: int
    last_event_at: str | None
    last_queued_at: str | None
    last_error: str | None
    unknown_instance_tokens: Dict[str, UnknownInstanceToken]  # by the name the address gave


class WebhookStatsReset(WebhookStats):
    success: Literal[True]


class WebhookDedupeCleared(BaseModel):
    success: Literal[True]
    removed: int
    remaining: int
    window_seconds: int
    cleared_all: bool


class WebhookDedupeEntry(BaseModel):
    """A title whose webhooks count as duplicates for now."""

    instance: str | None
    source: str
    event_type: str
    media_type: str  # the kind as the webhook named it
    media_id: str | None
    title: str  # as titles are compared, not as they are written
    year: int | None
    season_number: int | None
    dedupe_key: str
    last_seen_at: str


class WebhookDedupeEntries(BaseModel):
    query: str
    media_type: Literal[*LIBRARY_TYPES] | None
    count: int
    total: int  # how many matched before the limit
    window_seconds: int
    items: List[WebhookDedupeEntry]


@with_config(_AS_BUILT)
class UploadCacheEntry(TypedDict):
    """A file the upload cache holds, with where it was uploaded."""

    file_path: str
    uploaded_to_libraries: List[str]
    uploaded_to_library_keys: List[str]
    uploaded_editions: List[str]
    uploaded_media_types: List[str]
    server_libraries: NotRequired[List[str]]  # its libraries named by server, once the servers' ids are known


@with_config(_AS_BUILT)
class RecentUploadCacheEntry(TypedDict):
    """One of the cache's newest files, as the cache keeps it."""

    file_path: str
    uploaded_to_libraries: List[str]
    uploaded_to_library_keys: List[str]
    uploaded_to_rating_keys: List[str]
    uploaded_editions: List[str]
    uploaded_media_types: List[str]
    file_hash: NotRequired[str]
    server_libraries: NotRequired[List[str]]


class UploadCacheSummary(BaseModel):
    """The upload cache's size and its ten newest files, oldest first."""

    entries_count: int
    total_library_refs: int
    total_edition_refs: int
    entries: List[RecentUploadCacheEntry]


class UploadCachePage(BaseModel):
    query: str
    total: int
    offset: int
    limit: int
    has_more: bool
    entries: List[UploadCacheEntry]


class UploadCacheCleared(BaseModel):
    """What is left of the upload cache after a clear, every file of it."""

    success: Literal[True]
    removed: int
    cleared_file_path: str | None
    entries_count: int
    total_library_refs: int
    total_edition_refs: int
    entries: List[UploadCacheEntry]

