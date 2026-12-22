"""The IDarr settings, and what the IDarr routes answer with."""

from typing import Any, Dict, List, Literal

from pydantic import BaseModel, ConfigDict, Field, create_model, with_config
from typing_extensions import NotRequired, TypedDict

from models.artwork_drive import ARTWORK_TYPES
from models.job import JOB_STATUSES
from util.media_types import TITLE_TYPES

# Rows the routes build or pass on as plain dicts. A key one leaves out stays left out, and a key no model names is refused
_AS_BUILT = ConfigDict(extra="forbid")
# The cache cleanups that work on one sync target, and the one that clears out sync targets that are gone
CACHE_CLEANUPS = ("clear_all", "prune_unmatched", "purge_stale", "prune_targeted")
CLEAR_GONE_TARGETS = "prune_orphaned_scopes"
# What can be done with a pending title
PENDING_ACTIONS = ("resolve", "dismiss", "ignore")


class MakerIdarrConfig(BaseModel):
    sync_targets: list[dict[str, Any]] = Field(default_factory=list)
    tmdb_api_key: str = ""
    auto_rename_quick_add: bool = True
    auto_upload_quick_add: bool = False
    remove_non_image_files: bool = False
    show_unmatched: bool = False
    pending_matches: bool = False
    skip_collections: bool = False
    force_sync_after_run: bool = False
    show_in_workflow: bool = False
    limit: int | None = None
    frequency_days: int = 30
    recheck_limit: int | None = None     # most titles a run rechecks once past frequency_days (None = all of them)
    tvdb_frequency: int = 7
    duplicates_retention_days: int = 0   # auto-delete duplicates older than N days (0 = keep forever)


@with_config(_AS_BUILT)
class IdarrSyncTarget(TypedDict):
    """A drive IDarr works on, as the settings are read back."""

    personal_drive_id: str
    source_dir: str
    label: NotRequired[str]
    scope_token: NotRequired[str]  # what the target's cache, pending list and runs are kept under
    is_asset_drive: NotRequired[bool]  # only on an artwork drive
    is_psd_drive: NotRequired[bool]  # only on a PSD drive


# The settings as read back: every field of the settings, always there, and each sync target tidied
IdarrConfig = create_model("IdarrConfig", **{
    name: (List[IdarrSyncTarget] if name == "sync_targets" else field.annotation, ...)
    for name, field in MakerIdarrConfig.model_fields.items()
})


class IdarrConfigSaved(BaseModel):
    success: Literal[True]


@with_config(_AS_BUILT)
class IdarrLastRun(TypedDict, total=False):
    """A sync target's last run as it was saved. Empty when there is none."""

    completed_at: str | None
    stats: Dict[str, Any]
    details: Dict[str, Any]
    warnings: List[str]
    unmatched_count: int


@with_config(_AS_BUILT)
class IdarrRunOutcome(TypedDict):
    """What a quick add did with one file."""

    source_filename: str
    final_filename: str
    relative_path: str
    title: str
    year: int | None
    asset_key: NotRequired[str]  # a pending file's key in the pending list, else empty; a run saved before keys were kept has none
    status: Literal["uploaded", "ready", "ignored", "pending", "conflict", "upload_failed", "missing"]
    reason: str
    uploaded: bool


class IdarrRunResult(BaseModel):
    """How a quick add went, file by file."""

    job_id: int
    status: Literal[*JOB_STATUSES, "unknown"]  # the job's status, or "unknown" once the job is gone
    finished: bool
    outcomes: List[IdarrRunOutcome]
    upload_job_id: int | None  # the upload runs as its own job; `finished` waits on it too
    error: str


class IdarrPendingCount(BaseModel):
    count: int  # across every sync target


@with_config(_AS_BUILT)
class IdarrMatchReason(TypedDict):
    """Why a candidate fits a title: 70 for the same name or 40 for a close one, and 30 for the same year."""

    score: int
    reasons: List[str]
    summary: str


@with_config(ConfigDict(extra="ignore"))
class IdarrCandidate(TypedDict):
    """A TMDB title a pending one might be, as the lookup saved it. One saved by an early version may carry a review, which is left out."""

    tmdb_id: int
    tvdb_id: int | None
    imdb_id: str | None
    title: str
    year: int | None
    poster_url: str | None
    overview: str
    popularity: float
    vote_average: float
    media_type: Literal[*TITLE_TYPES]
    match_reason: IdarrMatchReason


@with_config(_AS_BUILT)
class IdarrResolutionEvent(TypedDict):
    """One thing done with a pending title, as it was saved."""

    resolved_at: str
    source: Literal["manual", "candidate", "tmdb_input"]  # ids typed in, a candidate picked, or a TMDB address typed in
    action: Literal[*PENDING_ACTIONS]
    tmdb_id: int | None
    tvdb_id: int | None
    imdb_id: str | None
    candidate_reason: IdarrMatchReason | None  # why the picked candidate fit
    tmdb_input: NotRequired[str | None]  # the TMDB address as typed; a resolve keeps it


@with_config(_AS_BUILT)
class IdarrSuggestedIds(TypedDict):
    tmdb_id: int | None
    tvdb_id: int | None
    imdb_id: str | None


@with_config(_AS_BUILT)
class IdarrCacheContext(TypedDict):
    matched: bool
    last_checked_at: str | None
    candidate_refreshed_at: str | None


@with_config(_AS_BUILT)
class IdarrPendingEntry(TypedDict):
    add_tmdb_url_here: str  # a TMDB address, "ignore", or these same words while nothing is filled in
    google_search: str
    files: str  # the title's first file, or empty


@with_config(_AS_BUILT)
class IdarrUnmatchedHistory(TypedDict):
    """How often the last 50 runs left the title unmatched."""

    unmatched_run_count: int
    last_unmatched_at: str | None
    source_path: NotRequired[str | None]  # the file the newest of those runs saw; there once a run has named the title


@with_config(_AS_BUILT)
class IdarrPendingItem(TypedDict):
    """A title waiting in the pending list, with what is saved about it."""

    asset_key: str
    title: str
    year: int | None
    type: str
    created_at: str | None
    updated_at: str | None
    suggested_ids: IdarrSuggestedIds
    cache_context: IdarrCacheContext
    preview_url: str | None
    source_filenames: List[str] | None
    files_type: Literal[*TITLE_TYPES] | None  # the type the last run gave the title's files
    asset_subtype: Literal[*ARTWORK_TYPES] | None  # the artwork folder its file sits in
    pending_status: Literal["resolved", "resolved_renamed"] | None
    conflict_files: List[str] | None
    conflict_file_tracked: List[bool] | None
    conflict_target_name: str | None
    conflict_file_previews: List[str | None] | None
    pending_entry: IdarrPendingEntry
    pending_reason: str | None
    candidates: List[IdarrCandidate]  # the first 10 saved
    resolution_history: List[IdarrResolutionEvent]  # the first 20 saved
    history: IdarrUnmatchedHistory


class IdarrPendingMatches(BaseModel):
    """One page of a sync target's pending titles, newest first."""

    items: List[IdarrPendingItem]
    total: int  # all of the sync target's pending titles
    limit: int | None
    offset: int


class IdarrPendingCleared(BaseModel):
    success: Literal[True]
    deleted: int


class IdarrPendingResolved(BaseModel):
    success: Literal[True]
    action: Literal[*PENDING_ACTIONS]  # what was done; "ignore" too when that word was typed as the TMDB address
    asset_key: str


class IdarrPendingIgnored(BaseModel):
    success: Literal[True]
    asset_key: str
    upload_job_id: int | None  # the job that uploads the file as it is, when that was asked for


class IdarrPendingCandidates(BaseModel):
    asset_key: str
    title: str
    year: int | None
    type: Literal[*TITLE_TYPES, "pending"]
    candidates: List[IdarrCandidate]
    resolution_history: List[IdarrResolutionEvent]


@with_config(_AS_BUILT)
class IdarrSourceFileArchived(TypedDict):
    """A source file set aside with the duplicates, or passed over when it is no longer there."""

    success: Literal[True]
    filename: str
    archived_path: str | None
    skipped: NotRequired[Literal[True]]


@with_config(_AS_BUILT)
class IdarrIgnoredTitle(TypedDict):
    """An ignored title as it is stored. The app writes the year and the time with every entry."""

    asset_key: str
    title: str
    type: str
    year: NotRequired[int | None]
    created_at: NotRequired[str | None]
    alias_keys: NotRequired[List[str]]  # the title's id keys, which count as this entry too


class IdarrIgnoredTitles(BaseModel):
    items: List[IdarrIgnoredTitle]


class IdarrIgnoredTitleAdded(BaseModel):
    success: Literal[True]
    asset_key: str


class IdarrIgnoredTitleRemoved(BaseModel):
    success: Literal[True]
    asset_key: str
    restored_pending: bool


class IdarrIgnoredTitlesImported(BaseModel):
    success: Literal[True]
    requested_titles: int
    resolved_entries: int
    added: int
    total: int


class IdarrIgnoredTitlesReplaced(BaseModel):
    success: Literal[True]
    requested_titles: int
    resolved_entries: int
    total: int


class IdarrCacheStats(BaseModel):
    total: int
    matched: int
    unmatched: int
    never_checked: int


class IdarrPurgedTitle(BaseModel):
    title: str
    year: int | None
    asset_key: str
    tmdb_id: int | None
    tvdb_id: int | None
    imdb_id: str | None


class IdarrCacheCleaned(BaseModel):
    success: Literal[True]
    action: Literal[*CACHE_CLEANUPS]
    deleted: int
    remaining: int
    purged_items: List[IdarrPurgedTitle]  # the titles a targeted cleanup removed, 20 at most


class IdarrGoneTargetsCleared(BaseModel):
    success: Literal[True]
    action: Literal[CLEAR_GONE_TARGETS]
    deleted: int
    runs_deleted: int
    cache_deleted: int
    pending_deleted: int
    settings_deleted: int
    legacy_runs_deleted: int
    orphaned_scopes: List[str]
    purged_items: List[IdarrPurgedTitle]


# One file change of the run and what taking it back did; `from` and `to` are the move back
IdarrRevertAction = with_config(_AS_BUILT)(TypedDict("IdarrRevertAction", {
    "operation": str | None,
    "status": Literal["reverted", "skipped", "error"],
    "reason": NotRequired[str],
    "from": NotRequired[str],
    "to": NotRequired[str],
    "deleted": NotRequired[str],
}))


class IdarrRunReverted(BaseModel):
    success: bool  # false when a change could not be taken back
    dry_run: bool
    run_id: int
    reverted: int
    skipped: int
    errors: int
    used_cache_rename_history: bool
    actions: List[IdarrRevertAction]  # 100 at most
