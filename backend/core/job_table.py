"""Every job the app runs and the name it goes by. The schedule, job log, notification and script hook lists read from here."""

from dataclasses import dataclass
from typing import Optional, Tuple

SYNC_SCHEDULE = "gdrive_sync"
# A notification choice that belongs to no job
SYSTEM_ERRORS_FEATURE = "system_errors"

SCHEDULE, LOG, NOTIFICATION, HOOK = "schedule", "log", "notification", "hook"


@dataclass(frozen=True)
class JobRow:
    name: str                           # what the app calls it; shown beside its script hook
    saved_as: Tuple[str, ...] = ()      # the job type a run is saved with
    schedule: Optional[str] = None      # what a schedule calls it
    log: Optional[str] = None           # its job log folder
    notification: Optional[str] = None  # its notification choice
    hook: Optional[str] = None          # its script hook


def _job(key: str, name: str, *has: str, saved_as: Optional[Tuple[str, ...]] = None) -> JobRow:
    """A job that goes by one name: a run is saved with it, and so is each thing the job has."""
    return JobRow(name, saved_as=(key,) if saved_as is None else saved_as, **{column: key for column in has})


# The order is the order of the Scripts rows and the job logs.
JOBS = (
    # Sync goes by several names: one schedule and one notification choice cover every kind of sync
    JobRow("Poster Drive Sync (One Drive)", saved_as=("sync_one",), schedule=SYNC_SCHEDULE, log="sync_one", notification="sync", hook="sync_one"),
    JobRow("Poster Drive Sync (All)", saved_as=("sync_all",), schedule=SYNC_SCHEDULE, log="sync_all", notification="sync", hook="sync_all"),
    JobRow("Artwork Drive Sync", saved_as=("artwork_sync",), schedule="artwork_sync", log="sync_one", notification="sync"),
    # An upload run is saved by how it was started
    _job("asset_upload", "Asset Upload", LOG, NOTIFICATION, saved_as=("asset_upload", "asset_upload_single", "asset_upload_webhook")),
    _job("workflow", "Workflow", SCHEDULE, LOG, NOTIFICATION, HOOK),
    _job("asset_renamer", "Asset Renamer", SCHEDULE, LOG, NOTIFICATION, HOOK),
    _job("border_replacer", "Border Replacer", SCHEDULE, LOG, HOOK),
    _job("overlays", "Overlays", SCHEDULE, LOG, HOOK),
    _job("tools", "Tools", SCHEDULE, LOG, NOTIFICATION),
    _job("unmatched_assets", "Unmatched Assets", SCHEDULE, LOG, NOTIFICATION, HOOK),
    _job("idarr", "IDarr", SCHEDULE, LOG, NOTIFICATION),
    _job("artwork_pull", "Artwork Pull", LOG),
    _job("maker_monitor", "Maker Monitor", SCHEDULE, NOTIFICATION),
    _job("match_report", "Match Report"),
    # A backup is not saved as a run
    _job("backup", "Backup", SCHEDULE, saved_as=()),
)


def _named(column: str) -> Tuple[str, ...]:
    """The names in one column, each once, in table order."""
    return tuple(dict.fromkeys(value for value in (getattr(job, column) for job in JOBS) if value))


SCHEDULE_TYPES = _named(SCHEDULE)
LOG_TYPES = _named(LOG)
NOTIFICATION_FEATURES = (*_named(NOTIFICATION), SYSTEM_ERRORS_FEATURE)
HOOK_LABELS = {job.hook: job.name for job in JOBS if job.hook}
