from sqlalchemy import Column, Integer, String, Text
from sqlalchemy.orm import Session
from sqlalchemy.sql import func
from datetime import datetime, timezone, timedelta
import time
from typing import Callable, Literal, Optional
from core.config import settings
from database import Base
from util.utc_datetime import UTCDateTime


JOB_TYPE_WORKFLOW = "workflow"
JOB_TYPE_ASSET_RENAMER = "asset_renamer"
JOB_TYPE_BORDER_REPLACER = "border_replacer"
JOB_TYPE_OVERLAYS = "overlays"
JOB_TYPE_TOOLS = "tools"
JOB_TYPE_UNMATCHED_ASSETS = "unmatched_assets"
JOB_TYPE_MATCH_REPORT = "match_report"
JOB_TYPE_IDARR = "idarr"
JOB_TYPE_ARTWORK_PULL = "artwork_pull"
JOB_TYPE_MAKER_MONITOR = "maker_monitor"
JOB_TYPE_ASSET_UPLOAD = "asset_upload"
JOB_TYPE_ASSET_UPLOAD_SINGLE = "asset_upload_single"
JOB_TYPE_ASSET_UPLOAD_WEBHOOK = "asset_upload_webhook"
# A sync run says what it ran on in its target
JOB_TYPE_SYNC_ONE = "sync_one"
JOB_TYPE_SYNC_ALL = "sync_all"
JOB_TYPE_ARTWORK_SYNC = "artwork_sync"

JOB_STATUS_PENDING = "pending"
JOB_STATUS_RUNNING = "running"
JOB_STATUS_COMPLETED = "completed"
JOB_STATUS_FAILED = "failed"
JOB_STATUS_CANCELLED = "cancelled"

# Every status a job can have. The frontend keeps the same list
JOB_STATUSES = (JOB_STATUS_PENDING, JOB_STATUS_RUNNING, JOB_STATUS_COMPLETED, JOB_STATUS_FAILED, JOB_STATUS_CANCELLED)
# The same list as a type, for the models a route answers with
JobStatus = Literal[*JOB_STATUSES]
JOB_STATUSES_ACTIVE = [JOB_STATUS_RUNNING, JOB_STATUS_PENDING]
JOB_STATUSES_RECENT_TERMINAL = [JOB_STATUS_COMPLETED, JOB_STATUS_FAILED, JOB_STATUS_CANCELLED]

JOB_HISTORY_KEEP_COMPLETED_DAYS = 30
JOB_HISTORY_KEEP_FAILED_DAYS = 14
JOB_HISTORY_MAX_PER_TYPE = 750


def all_drives_target(count: Optional[int] = None, group: Optional[str] = None) -> str:
    """The target of a sync of every drive, or of every drive in one group."""
    if group:
        return f"all {group} drives"
    return f"all {count} drives" if count and count > 1 else "all drives"


def format_start_message(action: str, *, dry_run: bool = False, qualifier: Optional[str] = None) -> str:
    """Build a consistent job start message."""
    message = f"Starting {action}"
    if qualifier:
        message = f"{message} {qualifier}"
    if dry_run:
        message = f"{message} (dry run)"
    return f"{message}..."


def format_complete_message(action: str, details: Optional[str] = None) -> str:
    """Build a consistent job completion message."""
    message = f"{action} complete"
    if details:
        message = f"{message}: {details}"
    return message


def format_workflow_step(step: int, total: int, text: str) -> str:
    """Build a workflow step status message."""
    return f"Step {step}/{total}: {text}"


def format_workflow_step_complete(step: int, total: int, text: str) -> str:
    """Build a workflow step completion status message."""
    return f"Step {step}/{total} complete: {text}"

class Job(Base):
    """
    Tracks background job status (sync, matching, processing).
    Used to display progress in dashboard.
    """
    __tablename__ = "jobs"

    id = Column(Integer, primary_key=True, index=True)
    job_type = Column(String, nullable=False)  # a JOB_TYPE_* name
    target = Column(String, nullable=True)  # what a sync run ran on: a drive, or "all 3 drives"
    status = Column(String, nullable=False)  # "pending", "running", "completed", "failed"
    progress = Column(Integer, default=0)  # 0-100 percentage
    message = Column(Text, nullable=True)  # Current status message
    error = Column(Text, nullable=True)  # Error details if failed
    started_at = Column(UTCDateTime, server_default=func.now())
    completed_at = Column(UTCDateTime, nullable=True)
    runner = Column(String, nullable=True)  # the function a queued job starts with, one of core/job_table's; empty once it has ended
    args = Column(Text, nullable=True)  # what that function is called with, as JSON; empty once it has ended
    result = Column(Text, nullable=True)  # what a finished job hands back to its page, as JSON: a Match Report, kept an hour

    def __repr__(self) -> str:
        return f"<Job(type='{self.job_type}', status='{self.status}', progress={self.progress})>"


def prune_job_history(
    db: Session,
    *,
    keep_completed_days: int = JOB_HISTORY_KEEP_COMPLETED_DAYS,
    keep_failed_days: int = JOB_HISTORY_KEEP_FAILED_DAYS,
    max_per_job_type: int = JOB_HISTORY_MAX_PER_TYPE,
) -> int:
    """Prune terminal job history by age and per-job-type cap.

    Rules:
    - Completed jobs older than keep_completed_days are deleted.
    - Failed jobs older than keep_failed_days are deleted.
    - A finished job saved without a finish time goes by its start time.
    - Remaining terminal rows are capped to max_per_job_type per exact job_type.
    """
    now = datetime.now(timezone.utc)
    completed_cutoff = now - timedelta(days=max(0, int(keep_completed_days)))
    failed_cutoff = now - timedelta(days=max(0, int(keep_failed_days)))

    deleted_total = 0

    deleted_total += db.query(Job).filter(
        Job.status == JOB_STATUS_COMPLETED,
        Job.completed_at.isnot(None),
        Job.completed_at < completed_cutoff,
    ).delete(synchronize_session=False)

    deleted_total += db.query(Job).filter(
        Job.status == JOB_STATUS_FAILED,
        Job.completed_at.isnot(None),
        Job.completed_at < failed_cutoff,
    ).delete(synchronize_session=False)

    # Cancelled jobs follow the same short retention as failed jobs.
    deleted_total += db.query(Job).filter(
        Job.status == JOB_STATUS_CANCELLED,
        Job.completed_at.isnot(None),
        Job.completed_at < failed_cutoff,
    ).delete(synchronize_session=False)

    # A finished run saved without a finish time goes by when it started
    for status, cutoff in ((JOB_STATUS_COMPLETED, completed_cutoff), (JOB_STATUS_FAILED, failed_cutoff), (JOB_STATUS_CANCELLED, failed_cutoff)):
        deleted_total += db.query(Job).filter(
            Job.status == status,
            Job.completed_at.is_(None),
            Job.started_at < cutoff,
        ).delete(synchronize_session=False)

    per_type_limit = max(1, int(max_per_job_type))
    job_types = [
        row[0]
        for row in db.query(Job.job_type)
        .filter(Job.status.in_(JOB_STATUSES_RECENT_TERMINAL))
        .distinct()
        .all()
        if row[0]
    ]

    for job_type in job_types:
        keep_ids = [
            row[0]
            for row in db.query(Job.id)
            .filter(Job.job_type == job_type, Job.status.in_(JOB_STATUSES_RECENT_TERMINAL))
            .order_by(Job.completed_at.desc().nullslast(), Job.started_at.desc().nullslast(), Job.id.desc())
            .limit(per_type_limit)
            .all()
        ]
        if not keep_ids:
            continue

        deleted_total += db.query(Job).filter(
            Job.job_type == job_type,
            Job.status.in_(JOB_STATUSES_RECENT_TERMINAL),
            ~Job.id.in_(keep_ids),
        ).delete(synchronize_session=False)

    # Committed even when nothing went: a delete holds the database's write lock until then
    db.commit()

    return int(deleted_total)


def throttle_progress(progress: Callable[[str, int, int, str], None]) -> Callable[[str, int, int, str], None]:
    """For per-item loops: pass a report on when its percent moved or the job socket's read interval went by."""
    interval = settings.job_ws_poll_interval_active
    last_percent = -1
    last_passed = 0.0

    def throttled(phase: str, current: int, total: int, message: str) -> None:
        nonlocal last_percent, last_passed
        percent = int((current / total) * 100) if total > 0 else 0
        now = time.monotonic()
        if percent != last_percent or now - last_passed >= interval:
            last_percent, last_passed = percent, now
            progress(phase, current, total, message)

    return throttled


def update_job_state(
    db: Session,
    job: Job,
    *,
    status: Optional[str] = None,
    progress: Optional[int] = None,
    message: Optional[str] = None,
    error: Optional[str] = None,
    completed_at: Optional[datetime] = None,
) -> None:
    """Update job fields and persist changes."""
    if status is not None:
        job.status = status
    if progress is not None:
        job.progress = progress
    if message is not None:
        job.message = message
    if error is not None:
        job.error = error
    if completed_at is not None:
        job.completed_at = completed_at
    if status in JOB_STATUSES_RECENT_TERMINAL:
        job.runner = job.args = None
    db.commit()

    should_prune = False
    if status is not None and status in JOB_STATUSES_RECENT_TERMINAL:
        should_prune = True
    elif completed_at is not None:
        should_prune = True

    if should_prune:
        prune_job_history(db)


def mark_job_failed(db: Session, job_id: int, error: Exception | str) -> None:
    """Mark a job as failed and set completion timestamp."""
    # a failed write leaves the session unusable until it is rolled back
    db.rollback()
    job = db.query(Job).filter(Job.id == job_id).first()
    if job:
        update_job_state(
            db,
            job,
            status=JOB_STATUS_FAILED,
            progress=100,
            error=str(error),
            completed_at=datetime.now(timezone.utc),
        )


def finalize_job_cancelled(db: Session, job_id: int, message: str = "Stopped by user") -> None:
    """Mark a job as cancelled (user-requested stop) and set completion timestamp."""
    job = db.query(Job).filter(Job.id == job_id).first()
    if job:
        update_job_state(
            db,
            job,
            status=JOB_STATUS_CANCELLED,
            message=message,
            completed_at=datetime.now(timezone.utc),
        )


def create_job(
    db: Session,
    job_type: str,
    message: str,
    status: str = JOB_STATUS_PENDING,
    progress: int = 0,
    target: Optional[str] = None,
) -> Job:
    """Create and persist a job record."""
    job = Job(
        job_type=job_type,
        target=target,
        status=status,
        progress=progress,
        message=message,
    )
    db.add(job)
    db.commit()
    db.refresh(job)
    return job