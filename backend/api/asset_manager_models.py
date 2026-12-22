"""What the Asset Manager routes answer with."""

from typing import List, Literal

from pydantic import BaseModel, with_config
from typing_extensions import TypedDict

from util.api_models import AS_BUILT
from util.media_types import TITLE_TYPES

# What a pick is for, and how much of a title it covers: one poster, season or artwork piece, or all of them
OVERRIDE_DOMAINS = ("poster", "artwork")
OVERRIDE_SCOPES = ("slot", "set")


class BorderOverlay(BaseModel):
    """A border frame: one the user uploaded, or one that comes with the app."""

    name: str
    source: Literal["user", "preset"]


class BorderOverlays(BaseModel):
    overlays: List[BorderOverlay]


class BorderOverlayDeleted(BaseModel):
    success: Literal[True]
    deleted: str


class RenamerConfig(BaseModel):
    """The Asset Renamer's settings, and what the install gives it to go by."""

    destination: str
    default_destination: str  # where assets go while the destination is blank
    is_docker: bool
    action_type: str
    asset_folders: bool
    dry_run: bool
    match_threshold: float


class SavedPosterOverride(BaseModel):
    """A pick of one drive, or one file on it, for a title's poster or artwork."""

    id: int
    media_type: Literal[*TITLE_TYPES]
    tmdb_id: int | None
    tvdb_id: int | None
    imdb_id: str | None
    title: str
    year: int | None
    domain: Literal[*OVERRIDE_DOMAINS]
    scope: Literal[*OVERRIDE_SCOPES]
    season: int | None
    slot: str | None  # an artwork pick's piece: logo, background, square, or an episode like S01E01
    drive_id: str
    file: str | None  # the whole path of the one file picked


@with_config(AS_BUILT)
class LibraryItem(TypedDict):
    """A title the Asset Renamer places for."""

    media_type: Literal[*TITLE_TYPES]
    title: str
    year: int | None
    tmdb_id: int | None
    tvdb_id: int | None
    imdb_id: str | None
    seasons: List[int]
    source: str  # the instance or library it came from
    poster_url: str | None
    thumb_url: str | None


@with_config(AS_BUILT)
class LibrarySearchResults(TypedDict):
    query: str
    count: int
    total: int  # the size of the whole library
    items: List[LibraryItem]
