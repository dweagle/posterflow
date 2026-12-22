"""The IDarr settings, and what the IDarr routes answer with."""

from typing import Any, Dict, List, Literal

from pydantic import BaseModel, ConfigDict, Field, create_model, with_config
from typing_extensions import NotRequired, TypedDict

from models.job import JOB_STATUSES

# Rows the routes build or pass on as plain dicts. A key one leaves out stays left out, and a key no model names is refused
_AS_BUILT = ConfigDict(extra="forbid")
# The cache cleanups that work on one sync target, and the one that clears out sync targets that are gone
CACHE_CLEANUPS = ("clear_all", "prune_unmatched", "purge_stale", "prune_targeted")
CLEAR_GONE_TARGETS = "prune_orphaned_scopes"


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
