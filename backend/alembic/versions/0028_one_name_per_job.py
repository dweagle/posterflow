"""each job goes by one name

Runs, schedules, settings, upload records and job logs saved under an older name move to the job's one name.
The scheduler's saved timers are cleared; it makes them again from the schedules when it starts.
A sync run keeps what it ran on in a column of its own.

Revision ID: 0028_one_name_per_job
Revises: 0027_streaming_server_logo
Create Date: 2026-12-08 00:00:00

"""
import json
import re
from pathlib import Path
from typing import Any, Callable, Optional, Sequence, Tuple, Union

from alembic import op
import sqlalchemy as sa

from core.config import settings as app_settings


# revision identifiers, used by Alembic.
revision: str = "0028_one_name_per_job"
down_revision: Union[str, None] = "0027_streaming_server_logo"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

RUN_NAMES = {
    "Poster Workflow": "workflow",
    "Poster Renamer": "asset_renamer",
    "Border Replacer": "border_replacer",
    "Overlays": "overlays",
    "Tools": "tools",
    "Unmatched Detection": "unmatched_assets",
    "Match Report": "match_report",
    "Plex Upload": "asset_upload",
    "Plex Upload Single": "asset_upload_single",
    "Plex Upload Webhook": "asset_upload_webhook",
}


def _named(match: re.Match) -> str:
    return match[1]


def _counted(match: re.Match) -> str:
    return f"all {match[1]} drives" if int(match[1]) > 1 else "all drives"


def _grouped(match: re.Match) -> str:
    return f"all {match[1]} drives"


# A sync run was saved under a title with the drive in it
SYNC_RUN_NAMES: Tuple[Tuple[str, str, Optional[Callable[[re.Match], str]]], ...] = (
    (r"Sync: (.+)", "sync_one", _named),
    (r"gdrive_sync:(.+)", "sync_one", _named),
    (r"gdrive_sync", "sync_one", None),
    (r"Sync All \((\d+) drives\)", "sync_all", _counted),
    (r"Sync All", "sync_all", None),
    (r"Sync Group \((.+)\)", "sync_all", _grouped),
    (r"Artwork Sync: (.+)", "artwork_sync", _named),
    (r"Artwork Sync All \((\d+) drives\)", "artwork_sync", _counted),
    (r"Artwork Sync All", "artwork_sync", None),
)
SCHEDULE_NAMES = {"sync": "gdrive_sync", "poster_workflow": "workflow", "poster_renamer": "asset_renamer"}
HOOK_NAMES = {"poster_workflow": "workflow", "unmatched": "unmatched_assets", "poster_renamer": "asset_renamer"}
NOTIFICATION_NAMES = {"plex_upload": "asset_upload", "poster_renamer": "asset_renamer"}
WORKFLOW_STEP_NAMES = {"plex_upload": "asset_upload"}
SIDEBAR_NAMES = {"plex-upload": "asset-upload", "poster-manager": "asset-manager", "poster-search": "asset-search"}
LOG_NAMES = {"plex_upload": "asset_upload", "poster_renamer": "asset_renamer"}
SETTING_PREFIX = ("plex_upload_", "asset_upload_")
# The renamer's older library pick gives way to the one the Asset Manager saves
SETTING_NAMES = {
    "poster_renamer_stats": "asset_renamer_stats",
    "poster_renamer_last_output": "asset_renamer_last_output",
    "poster_renamer_libraries": "asset_renamer_libraries",
}

SETTINGS = sa.table("settings", sa.column("key", sa.String), sa.column("value", sa.String))


def _sync_run(name: str) -> Optional[Tuple[str, Optional[str]]]:
    for pattern, job_type, target in SYNC_RUN_NAMES:
        match = re.fullmatch(pattern, name)
        if match:
            return job_type, target(match) if target else None
    return None


def _renamed_keys(saved: Any, names: dict) -> Any:
    """A saved map with its old names moved to the new ones. An entry already saved under the new name wins."""
    if not isinstance(saved, dict) or not set(names) & set(saved):
        return None
    return {names.get(key, key): value for key, value in saved.items() if key not in names or names[key] not in saved}


def _renamed_ids(saved: Any, names: dict) -> Any:
    """A saved list of items with their old ids moved to the new ones."""
    if not isinstance(saved, list) or not any(isinstance(item, dict) and item.get("id") in names for item in saved):
        return None
    return [{**item, "id": names[item["id"]]} if isinstance(item, dict) and item.get("id") in names else item for item in saved]


def _rewrite(conn: sa.Connection, table: sa.TableClause, column: str, where: Any, change: Callable[[Any], Any]) -> None:
    """Rewrite the saved JSON of every matching row. A value that does not parse, or needs no change, is left alone."""
    for rowid, raw in conn.execute(sa.select(sa.literal_column("rowid"), table.c[column]).where(where)).fetchall():
        try:
            changed = change(json.loads(raw)) if raw else None
        except (TypeError, ValueError):
            continue
        if changed is not None:
            conn.execute(table.update().where(sa.literal_column("rowid") == rowid).values({column: json.dumps(changed)}))


def _rename_runs(conn: sa.Connection) -> None:
    jobs = sa.table("jobs", sa.column("job_type", sa.String), sa.column("target", sa.String))
    for old, new in RUN_NAMES.items():
        conn.execute(jobs.update().where(jobs.c.job_type == old).values(job_type=new))
    for (name,) in conn.execute(sa.select(jobs.c.job_type).distinct()).fetchall():
        sync = _sync_run(name)
        if sync:
            conn.execute(jobs.update().where(jobs.c.job_type == name).values(job_type=sync[0], target=sync[1]))


def _rename_setting_keys(conn: sa.Connection) -> None:
    keys = {row[0] for row in conn.execute(sa.select(SETTINGS.c.key)).fetchall()}
    for key in sorted(keys):
        old_prefix, new_prefix = SETTING_PREFIX
        new = new_prefix + key[len(old_prefix):] if key.startswith(old_prefix) else SETTING_NAMES.get(key)
        if not new:
            continue
        # A setting already saved under the new name wins
        if new in keys:
            conn.execute(SETTINGS.delete().where(SETTINGS.c.key == key))
        else:
            conn.execute(SETTINGS.update().where(SETTINGS.c.key == key).values(key=new))


def _move_job_logs() -> None:
    logs_dir = Path(app_settings.log_file).parent
    for old, new in LOG_NAMES.items():
        source, target = logs_dir / old, logs_dir / new
        if not source.is_dir() or target.exists():
            continue
        try:
            source.rename(target)
            for log in target.glob(f"{old}.*"):
                log.rename(log.with_name(new + log.name[len(old):]))
        except OSError:
            # The old logs stay where they are; new runs start a new folder
            pass


def _forget_saved_timers(conn: sa.Connection) -> None:
    """The scheduler makes its timers again from the schedules at every start. One saved under a function's older name cannot be read back."""
    if "apscheduler_jobs" in sa.inspect(conn).get_table_names():
        conn.execute(sa.text("DELETE FROM apscheduler_jobs"))


def upgrade() -> None:
    conn = op.get_bind()
    op.add_column("jobs", sa.Column("target", sa.String(), nullable=True))
    _rename_runs(conn)
    schedules = sa.table("schedules", sa.column("job_type", sa.String))
    for old, new in SCHEDULE_NAMES.items():
        conn.execute(schedules.update().where(schedules.c.job_type == old).values(job_type=new))
    _forget_saved_timers(conn)

    op.drop_index("ix_plex_upload_records_file_path", table_name="plex_upload_records")
    op.drop_index("ix_plex_upload_records_id", table_name="plex_upload_records")
    op.rename_table("plex_upload_records", "asset_upload_records")
    op.create_index("ix_asset_upload_records_id", "asset_upload_records", ["id"], unique=False)
    op.create_index("ix_asset_upload_records_file_path", "asset_upload_records", ["file_path"], unique=True)

    _rename_setting_keys(conn)
    for key, change in (
        ("post_job_hooks", lambda saved: _renamed_keys(saved, HOOK_NAMES)),
        ("discord_notifications_features", lambda saved: _renamed_keys(saved, NOTIFICATION_NAMES)),
        ("apprise_notifications_features", lambda saved: _renamed_keys(saved, NOTIFICATION_NAMES)),
        ("poster_flow_config", lambda saved: _renamed_keys(saved, WORKFLOW_STEP_NAMES)),
        ("sidebar_config", lambda saved: _renamed_ids(saved, SIDEBAR_NAMES)),
    ):
        _rewrite(conn, SETTINGS, "value", SETTINGS.c.key == key, change)
    workflows = sa.table("workflows", sa.column("config", sa.String))
    _rewrite(conn, workflows, "config", sa.true(), lambda saved: _renamed_keys(saved, WORKFLOW_STEP_NAMES))

    _move_job_logs()


def downgrade() -> None:
    # Data migrations are not reversible
    pass
