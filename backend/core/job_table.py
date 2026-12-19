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
    runs: Tuple[str, ...] = ()          # the functions a queued run of it starts with, each as "module:function"


def _job(key: str, name: str, *has: str, saved_as: Optional[Tuple[str, ...]] = None, runs: Tuple[str, ...] = ()) -> JobRow:
    """A job that goes by one name: a run is saved with it, and so is each thing the job has."""
    return JobRow(name, saved_as=(key,) if saved_as is None else saved_as, runs=runs, **{column: key for column in has})


# The order is the order of the Scripts rows and the job logs.
JOBS = (
    # Sync goes by several names: one schedule and one notification choice cover every kind of sync
    JobRow("Poster Drive Sync (One Drive)", saved_as=("sync_one",), schedule=SYNC_SCHEDULE, log="sync_one", notification="sync", hook="sync_one",
           runs=("modules.sync:run_sync_one_job", "modules.sync:run_sync_one_task")),
    JobRow("Poster Drive Sync (All)", saved_as=("sync_all",), schedule=SYNC_SCHEDULE, log="sync_all", notification="sync", hook="sync_all",
           runs=("modules.sync:run_sync_all_job", "modules.sync:run_sync_all_task", "modules.sync:run_sync_group_job")),
    JobRow("Artwork Drive Sync", saved_as=("artwork_sync",), schedule="artwork_sync", log="sync_one", notification="sync",
           runs=("modules.artwork_sync:run_artwork_sync_task", "modules.sync:run_sync_all_job", "modules.sync:run_sync_all_task")),
    # An upload run is saved by how it was started
    _job("asset_upload", "Asset Upload", LOG, NOTIFICATION, saved_as=("asset_upload", "asset_upload_single", "asset_upload_webhook"),
         runs=("modules.upload:run_asset_upload_background_job", "modules.upload:run_plex_single_manual_background_job", "modules.upload:run_plex_webhook_background_job")),
    _job("workflow", "Workflow", SCHEDULE, LOG, NOTIFICATION, HOOK, runs=("modules.flow:run_flow_background_job",)),
    _job("asset_renamer", "Asset Renamer", SCHEDULE, LOG, NOTIFICATION, HOOK, runs=("modules.renamer:run_rename_background_job",)),
    _job("border_replacer", "Border Replacer", SCHEDULE, LOG, HOOK, runs=("modules.border:run_border_replacer_background_job",)),
    _job("overlays", "Overlays", SCHEDULE, LOG, HOOK, runs=("modules.overlays:run_overlays_background_job",)),
    _job("tools", "Tools", SCHEDULE, LOG, NOTIFICATION, runs=("modules.tools:run_tool_background_job",)),
    _job("unmatched_assets", "Unmatched Assets", SCHEDULE, LOG, NOTIFICATION, HOOK, runs=("modules.unmatched:run_unmatched_detection_background_job",)),
    _job("idarr", "IDarr", SCHEDULE, LOG, NOTIFICATION,
         runs=("modules.idarr:run_idarr_background_job", "modules.idarr:run_idarr_sync_background_job",
               "modules.idarr:run_idarr_targeted_upload_job", "modules.idarr:run_idarr_file_upload_job")),
    _job("artwork_pull", "Artwork Pull", LOG, runs=("modules.artwork_pull:run_artwork_pull_background_job",)),
    _job("maker_monitor", "Maker Monitor", SCHEDULE, NOTIFICATION, runs=("modules.maker_monitor:run_maker_monitor_background_job",)),
    _job("match_report", "Match Report", runs=("modules.match_report:run_match_report_background_job",)),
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
# Every function the queue may start a job with
RUNNERS = frozenset(place for job in JOBS for place in job.runs)
