"""What the Asset Upload routes answer with."""

from typing import List, Literal

from pydantic import BaseModel, ConfigDict, with_config
from typing_extensions import NotRequired, TypedDict

from api.settings import SavedLibraryConfig
from models.job import JobStatus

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
