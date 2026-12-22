"""What the Asset Manager routes answer with."""

from typing import Dict, List, Literal, Optional

from pydantic import BaseModel, with_config
from typing_extensions import NotRequired, TypedDict

from models.artwork_drive import ITEM_ARTWORK_TYPES
from models.job import JOB_STATUSES
from util.api_models import AS_BUILT
from util.media_types import LIBRARY_TYPES, MEDIA_GROUPS, TITLE_TYPES

# What a pick is for, and how much of a title it covers: one poster, season or artwork piece, or all of them
OVERRIDE_DOMAINS = ("poster", "artwork")
OVERRIDE_SCOPES = ("slot", "set")


class BorderOverlay(BaseModel):
    """A border frame: one the user uploaded, or one that comes with the app."""

    name: str
    source: Literal["user", "preset"]


class BorderOverlays(BaseModel):
    overlays: List[BorderOverlay]


class BorderOverlayUploaded(BaseModel):
    success: Literal[True]
    name: str
    source: Literal["user"]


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


# ---------------------------------------------------------------- the last rename's stats


@with_config(AS_BUILT)
class DriveUsage(TypedDict):
    """A poster drive in the last rename: the files of its that were placed, and the ones another drive's file went ahead of."""

    drive_id: str
    name: str
    style: str
    count: int
    outranked: int


@with_config(AS_BUILT)
class ArtworkDriveUsage(TypedDict):
    drive_id: str
    name: str
    count: int
    outranked: int


class RenameStats(BaseModel):
    """The last rename's counts, beside how many files the subscribed drives hold."""

    total_posters: int
    matched_posters: int
    unmatched_posters: int
    collections: int
    movies: int
    shows: int
    last_scan: str | None  # when a subscribed drive last synced
    style_counts: Dict[str, int]
    drive_usage: List[DriveUsage]
    artwork_drive_usage: List[ArtworkDriveUsage]


class RenamedTitle(TypedDict):
    """A title a drive's file was placed for. A rename by an early version kept the title, year and type alone."""

    title: str
    year: int | None
    type: Literal[*TITLE_TYPES]
    tmdb_id: NotRequired[int | None]
    tvdb_id: NotRequired[int | None]
    imdb_id: NotRequired[str | None]
    poster_url: NotRequired[str | None]
    available: NotRequired[bool | None]


@with_config(AS_BUILT)
class RenamedPoster(RenamedTitle):
    season: int | None
    drive_id: NotRequired[str | None]  # named on a title placed in a style other than the first choice
    file: NotRequired[str]


@with_config(AS_BUILT)
class RenamedArtwork(RenamedTitle):
    season: None
    slot: str  # logo, background or square
    file: NotRequired[str]


@with_config(AS_BUILT)
class RenamedCards(RenamedTitle):
    """A season's episode cards from one folder, packed into one entry."""

    season: int
    folder: str
    cards: Dict[str, str]  # an episode like S01E01, and its file's name


@with_config(AS_BUILT)
class RenameStatsItems(TypedDict):
    """The titles behind the last rename's counts, by style or by drive."""

    style_fallbacks: Dict[str, List[RenamedPoster]]
    drive_outranked: Dict[str, List[RenamedPoster]]
    artwork_drive_items: Dict[str, List[RenamedArtwork | RenamedCards]]
    artwork_drive_outranked: Dict[str, List[RenamedArtwork | RenamedCards]]


# ---------------------------------------------------------------- unmatched titles


@with_config(AS_BUILT)
class UnmatchedCount(TypedDict):
    """How many titles a detection looked at, and how many of them have nothing placed."""

    total: int
    unmatched: int
    percent_complete: float


@with_config(AS_BUILT)
class UnmatchedMovieCount(UnmatchedCount):
    released: int
    unreleased: int
    attention: NotRequired[int]  # titles with a placed folder detection cannot use; counted for posters


@with_config(AS_BUILT)
class UnmatchedShowCount(UnmatchedCount):
    continuing: int
    upcoming: int
    attention: NotRequired[int]


@with_config(AS_BUILT)
class UnmatchedCountWithAttention(UnmatchedCount):
    attention: NotRequired[int]


@with_config(AS_BUILT)
class UnmatchedLibraryCollections(UnmatchedCount):
    library_type: NotRequired[str]  # the kind of library the collections are in, as the server names it


@with_config(AS_BUILT)
class UnmatchedLibraryCounts(TypedDict):
    """One instance's or library's counts, for the kinds of title it holds."""

    movies: NotRequired[UnmatchedCount]
    shows: NotRequired[UnmatchedCount]
    collections: NotRequired[UnmatchedLibraryCollections]
    episodes: NotRequired[UnmatchedCount]


@with_config(AS_BUILT)
class UnmatchedSummary(TypedDict):
    movies: UnmatchedMovieCount
    shows: UnmatchedShowCount
    seasons: UnmatchedCount
    collections: UnmatchedCountWithAttention
    grand_total: UnmatchedCountWithAttention
    by_library: Dict[str, UnmatchedLibraryCounts]
    episodes: NotRequired[UnmatchedCount]  # episode cards alone


@with_config(AS_BUILT)
class UnmatchedAttention(TypedDict):
    """Why a title with a placed folder still reads as unmatched: the folder's name is what needs fixing."""

    reason: str
    folder: str
    message: str


@with_config(AS_BUILT)
class UnmatchedTitle(TypedDict):
    """A title with nothing placed. A detection by an early version kept the title, year and instance alone."""

    title: str
    year: int | None
    instance: str  # the instance or library it is listed under
    tmdb_id: NotRequired[int | None]
    tvdb_id: NotRequired[int | None]
    imdb_id: NotRequired[str | None]
    poster_url: NotRequired[str | None]
    thumb_url: NotRequired[str | None]
    available: NotRequired[bool | None]
    source: NotRequired[str | None]  # named for a title a media server or a manual entry lists
    added: NotRequired[str | None]
    release_date: NotRequired[str | None]
    attention: NotRequired[UnmatchedAttention]


@with_config(AS_BUILT)
class UnmatchedShow(UnmatchedTitle):
    missing_seasons: List[int]
    missing_main_poster: bool
    missing_episodes: NotRequired[List[str]]  # episode cards alone: each episode like S01E01
    episode_count: NotRequired[int]


@with_config(AS_BUILT)
class UnmatchedTitles(TypedDict):
    movies: List[UnmatchedTitle]
    shows: List[UnmatchedShow]
    collections: List[UnmatchedTitle]


@with_config(AS_BUILT)
class UnmatchedResults(TypedDict):
    """What the last detection found, for posters or for one kind of artwork."""

    summary: UnmatchedSummary
    unmatched: UnmatchedTitles
    last_run: str | None


# Episode cards are listed once a detection has looked for them
ArtworkUnmatchedResults = with_config(AS_BUILT)(TypedDict("ArtworkUnmatchedResults", {
    **{artwork_type: UnmatchedResults for artwork_type in ITEM_ARTWORK_TYPES},
    "card": NotRequired[UnmatchedResults],
    "last_run": str | None,
}))


@with_config(AS_BUILT)
class UnmatchedIgnoreEntry(TypedDict):
    """A title hidden from unmatched detection."""

    media_type: Literal[*TITLE_TYPES]
    title: str
    year: int | None
    tmdb_id: int | None
    tvdb_id: int | None
    imdb_id: str | None


class UnmatchedIgnoreList(BaseModel):
    items: List[UnmatchedIgnoreEntry]


# ---------------------------------------------------------------- the match report


@with_config(AS_BUILT)
class MatchReportItem(TypedDict):
    """The unmatched row the report is for."""

    media_type: Literal[*MEDIA_GROUPS]
    title: str
    year: int | None
    tmdb_id: int | None
    tvdb_id: int | None
    imdb_id: str | None
    missing_seasons: List[int]
    missing_main: bool
    artwork_type: Literal[*ITEM_ARTWORK_TYPES] | None  # none for a poster report


@with_config(AS_BUILT)
class MatchReportIds(TypedDict):
    tmdb_id: int | None
    tvdb_id: int | None
    imdb_id: str | None


@with_config(AS_BUILT)
class MatchReportLibraryRecord(TypedDict):
    """The title as one instance or library lists it."""

    instance: str | None
    title: str | None
    year: int | None
    folder: str | None
    folder_has_year: bool
    tmdb_id: int | None
    tvdb_id: int | None
    imdb_id: str | None
    monitored: bool | None
    status: str | None
    available: bool | None
    source: str | None  # named for a media server's record, whose monitored and available are not an Arr's
    alternate_titles: List[str]
    seasons_with_episodes: List[int]


@with_config(AS_BUILT)
class MatchReportLibrary(TypedDict):
    found: bool
    records: List[MatchReportLibraryRecord]
    manual_entry: bool
    on_ignore_list: bool
    excluded_by: List[str]  # the detection filters that leave the title out
    effective_ids: MatchReportIds
    ids_source: str


@with_config(AS_BUILT)
class MatchReportReference(TypedDict):
    """What TMDB or TVDB has for the title; or why it was not asked (skipped), or what went wrong (error)."""

    skipped: NotRequired[str]
    error: NotRequired[str]
    tmdb_id: NotRequired[int | None]
    tvdb_id: NotRequired[int | None]
    imdb_id: NotRequired[str | None]
    title: NotRequired[str]
    year: NotRequired[int | None]
    alternate_titles: NotRequired[List[str]]
    alternate_titles_total: NotRequired[int]


@with_config(AS_BUILT)
class MatchReportServer(TypedDict):
    """One media server's answer: the title as it has it, that it has none (missing), or what went wrong (error)."""

    instance: str
    type: str
    error: NotRequired[str]
    missing: NotRequired[Literal[True]]
    title: NotRequired[str | None]
    year: NotRequired[int | None]
    library: NotRequired[str | None]
    tmdb_id: NotRequired[int | None]
    tvdb_id: NotRequired[int | None]
    imdb_id: NotRequired[str | None]


@with_config(AS_BUILT)
class MatchReportServers(TypedDict):
    """The title on the first media server that has it, and every server's own answer; or why there is none."""

    skipped: NotRequired[str]
    error: NotRequired[str]
    missing: NotRequired[str]
    servers: NotRequired[List[MatchReportServer]]
    instance: NotRequired[str]
    type: NotRequired[str]
    title: NotRequired[str | None]
    year: NotRequired[int | None]
    library: NotRequired[str | None]
    tmdb_id: NotRequired[int | None]
    tvdb_id: NotRequired[int | None]
    imdb_id: NotRequired[str | None]


@with_config(AS_BUILT)
class MatchReportReferences(TypedDict):
    tmdb: MatchReportReference
    tvdb: MatchReportReference
    plex: MatchReportServers  # every kind of media server


@with_config(AS_BUILT)
class MatchReportPlaced(TypedDict):
    """The folder the renamer already holds for the title, read the way detection reads it."""

    layout: Literal["folders", "flat"]
    name: str
    files: List[str]
    year: int | None
    type: str | None
    tmdb_id: int | None
    tvdb_id: int | None
    imdb_id: str | None
    season_numbers: List[int]
    has_main: bool
    matched: bool
    reason: str
    retrievable: bool  # whether detection's own lookup finds the folder
    retrieved_by: str | None
    id_conflicts: List[str]
    siblings: List[str]


@with_config(AS_BUILT)
class MatchReportDrive(TypedDict):
    name: str
    style_type: str
    local_path: str
    last_synced: str | None
    missing: bool


@with_config(AS_BUILT)
class MatchReportDrives(TypedDict):
    scanned: List[MatchReportDrive]
    total_assets: int
    error: str | None


@with_config(AS_BUILT)
class MatchReportCandidate(TypedDict):
    """A poster or artwork set on a drive that the matcher took, or turned down for a reason it gives."""

    title: str | None
    year: int | None
    type: str | None
    tmdb_id: int | None
    tvdb_id: int | None
    imdb_id: str | None
    drive: str | None
    files: List[str]
    season_numbers: List[int]
    has_main: bool
    malformed_tags: List[str]  # text that looks like an id tag and is not read as one
    file_ids: MatchReportIds | None  # ids on the files of a set that has none of its own
    found_by: Literal["id", "title"]
    matched: bool
    reason: str
    newest_file: str | None
    artwork_types: List[str] | None  # an artwork report alone: the kinds the set holds


@with_config(AS_BUILT)
class MatchReportCandidates(TypedDict):
    considered: int
    shown: int
    omitted: int
    id_pool: int
    items: List[MatchReportCandidate]


@with_config(AS_BUILT)
class MatchReportUnscannable(TypedDict):
    """A file that looks like the title's and sits where the scan never looks."""

    file: str
    drive_dir: str
    reason: str


@with_config(AS_BUILT)
class MatchReportOtherDriveHit(TypedDict):
    """A match on a subscribed drive that is not in the drive order."""

    title: str | None
    year: int | None
    drive: str | None
    reason: str
    files: List[str]


@with_config(AS_BUILT)
class MatchReportCloseTitle(TypedDict):
    title: str | None
    year: int | None
    similarity: float
    files: List[str]


@with_config(AS_BUILT)
class MatchReportVerdict(TypedDict):
    level: Literal["problem", "ok", "info"]
    code: str
    message: str


@with_config(AS_BUILT)
class MatchReport(TypedDict):
    """Why one unmatched row has nothing placed: what the library, the drives and the renamer's folder hold for it."""

    generated_at: str
    app_version: str
    item: MatchReportItem
    library: MatchReportLibrary
    reference: MatchReportReferences
    placed: MatchReportPlaced | None  # none when nothing is placed, and for an artwork report
    drives: MatchReportDrives
    candidates: MatchReportCandidates
    unscannable: List[MatchReportUnscannable]
    nonpriority_hits: List[MatchReportOtherDriveHit]
    close_titles: List[MatchReportCloseTitle]
    verdicts: List[MatchReportVerdict]


@with_config(AS_BUILT)
class MatchReportResult(TypedDict):
    report: MatchReport
    report_text: str
    filename: str


class MatchReportStatus(BaseModel):
    """A match report's job, and the report once it is done. Expired: done, and its report is past its hour."""

    job_id: int
    status: Literal[*JOB_STATUSES, "expired"]
    progress: int
    message: str | None
    error: str | None
    result: MatchReportResult | None


# ---------------------------------------------------------------- the search for a title's ids


@with_config(AS_BUILT)
class TmdbCandidate(TypedDict):
    """A title a search found on TMDB, or a show on TVDB that TMDB does not know."""

    tmdb_id: int | None  # none for TVDB's show
    tvdb_id: int | None
    imdb_id: str | None
    title: str
    year: int | None
    poster_url: str | None
    overview: str
    popularity: float
    media_type: Literal[*TITLE_TYPES, "person"]
    match_reason: str
    auto_matched: NotRequired[bool]  # found by an id the search carried; left out for a person
    source: NotRequired[Literal["tvdb"]]


@with_config(AS_BUILT)
class TmdbSearchResults(TypedDict):
    candidates: List[TmdbCandidate]


class ManualMedia(BaseModel):
    """A title added by hand, for a library no Arr manages."""

    id: int
    title: str
    year: Optional[int]
    media_type: Literal[*LIBRARY_TYPES]
    tmdb_id: Optional[int]
    tvdb_id: Optional[int]
    imdb_id: Optional[str]
    seasons: List[int]  # the seasons a show was given, 0 for its specials
    created_at: Optional[str]


class ManualMediaList(BaseModel):
    entries: List[ManualMedia]


class ManualMediaAdded(BaseModel):
    success: Literal[True]
    entry: ManualMedia


class ManualMediaDeleted(BaseModel):
    success: Literal[True]
    deleted_id: int

