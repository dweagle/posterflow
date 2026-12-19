"""
The job queue. The jobs table is the queue: a job waits as a 'pending' row that says what it
runs and with what, and the oldest waiting rows are started as slots come free.
"""
import ctypes
import gc
import importlib
import inspect
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

from sqlalchemy.orm import Session

from core.config import settings
from core.job_cancel import JobCancelled, clear_cancel
from core.job_table import RUNNERS
from core.logging import log_debug, log_error, log_warning
from database import SessionLocal
from models.job import (
    Job,
    JOB_STATUS_CANCELLED,
    JOB_STATUS_FAILED,
    JOB_STATUS_PENDING,
    JOB_STATUS_RUNNING,
    JOB_STATUSES_ACTIVE,
    JOB_TYPE_IDARR,
    finalize_job_cancelled,
    prune_job_history,
    update_job_state,
)


def place_of(job_func: Callable[..., Any]) -> str:
    """Where a job function lives, as its job row keeps it. Only a function the jobs table lists has one."""
    place = f"{getattr(job_func, '__module__', '?')}:{getattr(job_func, '__name__', '?')}"
    if place not in RUNNERS:
        raise ValueError(f"{place} is not a function the jobs table lists, so the queue cannot start a job with it")
    return place


def runner_at(place: str) -> Callable[..., Any]:
    """The job function a job row names."""
    if place not in RUNNERS:
        raise ValueError(f"The job's row names '{place}', which is not a function the jobs table lists")
    module, name = place.split(":")
    return getattr(importlib.import_module(module), name)


def saved_args(args: Tuple[Any, ...], kwargs: Dict[str, Any]) -> str:
    """A job's arguments as its row keeps them. They have to come back from the row exactly as they went in."""
    given = {"args": list(args), "kwargs": kwargs}
    try:
        saved = json.dumps(given)
    except (TypeError, ValueError) as error:
        raise TypeError(f"A job's arguments have to be plain data (text, numbers, lists, text-keyed maps): {error}")
    if json.loads(saved) != given:
        raise TypeError("A job's arguments have to be plain data (text, numbers, lists, text-keyed maps): these would come back changed")
    return saved


def job_arguments(job: Job) -> Dict[str, Any]:
    """What a waiting or running job was queued with, each value under its function's name for it."""
    if not job.runner or not job.args:
        return {}
    given = json.loads(job.args)
    return dict(inspect.signature(runner_at(job.runner)).bind(*given["args"], **given["kwargs"]).arguments)


def _finalize_abandoned_job(job_id: int, exc: BaseException) -> None:
    """A runner that raised without closing out its row leaves a job 'running' that nobody
    will ever finish (Stop can only write 'Stopping…'). Close it from the exception type."""
    db = SessionLocal()
    try:
        job = db.query(Job).filter(Job.id == job_id).first()
        if job is None or job.status not in JOB_STATUSES_ACTIVE:
            return
        was = job.status
        if isinstance(exc, JobCancelled):
            finalize_job_cancelled(db, job_id)
        else:
            update_job_state(db, job, status=JOB_STATUS_FAILED, progress=100, error=str(exc), completed_at=datetime.now(timezone.utc))
        log_warning("QUEUE", f"Job {job_id} raised {type(exc).__name__} while still '{was}'; marked {job.status}", job_id=job_id)
    except Exception as e:
        log_error("QUEUE", f"Could not finalize abandoned job {job_id}: {e}", job_id=job_id)
    finally:
        db.close()


def close_out_unfinished_jobs(db: Session) -> Tuple[List[Job], int]:
    """At startup: fail the jobs the app's last run left running, and the waiting ones that have
    nothing saved to start them with. A job that was still waiting in the queue keeps its place.
    Returns the jobs failed and how many are left waiting."""
    unfinished = db.query(Job).filter(Job.status.in_(JOB_STATUSES_ACTIVE)).all()
    stale = [job for job in unfinished if job.status != JOB_STATUS_PENDING or not job.runner]
    for job in stale:
        job.status = JOB_STATUS_FAILED
        if job.job_type == JOB_TYPE_IDARR:
            job.error = 'Stale IDarr job after application shutdown; job was not resumed'
        else:
            job.error = 'Job interrupted by application restart'
        job.completed_at = datetime.now(timezone.utc)
        job.runner = job.args = None
    if stale:
        db.commit()
        prune_job_history(db)
    return stale, len(unfinished) - len(stale)


def _trim_process_memory() -> None:
    """Run GC and call malloc_trim(0) to return freed heap pages to the OS after large jobs."""
    gc.collect()
    try:
        ctypes.CDLL("libc.so.6").malloc_trim(0)
    except Exception:  # nosec B110
        pass


def _claim(job_id: int) -> Optional[Tuple[Callable[..., Any], List[Any], Dict[str, Any]]]:
    """Take a waiting job: its row goes to 'running' and its function and arguments come back.
    None when the row is no longer waiting, which is how a job stopped in the queue never starts."""
    db = SessionLocal()
    try:
        taken = db.query(Job).filter(Job.id == job_id, Job.status == JOB_STATUS_PENDING).update({"status": JOB_STATUS_RUNNING}, synchronize_session=False)
        db.commit()
        if not taken:
            return None
        place, args = db.query(Job.runner, Job.args).filter(Job.id == job_id).one()
        given = json.loads(args)
        return runner_at(place), given["args"], given["kwargs"]
    finally:
        db.close()


def run_job(job_id: int, on_start: Optional[Callable[[], None]] = None) -> bool:
    """Run one waiting job from its row, on the calling thread. False when the row was no longer
    waiting, so nothing ran. A job that raises without closing out its row is closed out here,
    and what it raised goes on to the caller."""
    try:
        start = _claim(job_id)
        if start is None:
            return False
        job_func, args, kwargs = start
        if on_start is not None:
            on_start()
        job_func(*args, **kwargs)
        return True
    except BaseException as exc:
        _finalize_abandoned_job(job_id, exc)
        raise


class JobQueueManager:
    """Starts the jobs the table has waiting, a few at a time, each on a thread of its pool."""

    def __init__(self, max_concurrent: Optional[int] = None) -> None:
        if max_concurrent is None:
            max_concurrent = settings.max_concurrent_jobs
        self.max_concurrent = max_concurrent
        self.executor = self._create_executor()
        self.lock = threading.Lock()
        self._is_shutdown = False
        # The jobs this queue has started and not yet seen end
        self._started: set[int] = set()
        # Set in a job's own process, where nothing is started: told of each job queued there
        self._tell_app: Optional[Callable[[int], None]] = None

    def only_queues(self, tell_app: Callable[[int], None]) -> None:
        """For a job's own process: a job queued here is saved for the app to start, and
        `tell_app` is called with its id."""
        self._tell_app = tell_app

    def _create_executor(self) -> ThreadPoolExecutor:
        return ThreadPoolExecutor(max_workers=self.max_concurrent, thread_name_prefix="job_")

    def _ensure_executor_ready(self) -> None:
        if not self._is_shutdown:
            return
        self.executor = self._create_executor()
        self._is_shutdown = False
        self._started = set()

    def submit(self, job_func: Callable[..., Any], job_id: int, *args: Any, db: Session, **kwargs: Any) -> None:
        """Queue a job: its waiting row gets the function and the arguments it is to run with,
        saved through the caller's session. A function the jobs table does not list, or arguments
        that are not plain data, fail the job and raise."""
        try:
            start = {"runner": place_of(job_func), "args": saved_args(args, kwargs)}
        except (TypeError, ValueError) as error:
            job = db.query(Job).filter(Job.id == job_id).first()
            if job is not None:
                update_job_state(db, job, status=JOB_STATUS_FAILED, progress=100, error=str(error), completed_at=datetime.now(timezone.utc))
            raise
        queued = db.query(Job).filter(Job.id == job_id, Job.status == JOB_STATUS_PENDING).update(start, synchronize_session=False)
        db.commit()
        if not queued:
            log_debug("QUEUE", f"Job {job_id} not queued (its record is not waiting)")
            return
        if self._tell_app is not None:
            self._tell_app(job_id)
            return
        with self.lock:
            self._ensure_executor_ready()
        self.look()
        with self.lock:
            started = job_id in self._started
            active = len(self._started)
        position = 0 if started else self._position(job_id)
        if position:
            log_debug("QUEUE", f"Job {job_id} waiting (position {position} in queue, {active}/{self.max_concurrent} slots active)")

    def start(self) -> None:
        """The app is up: start what was left waiting when it last went down."""
        with self.lock:
            self._ensure_executor_ready()
        self.look()

    def look(self) -> None:
        """Start the oldest waiting jobs, as far as slots are free. Never raises."""
        with self.lock:
            if self._is_shutdown or self._tell_app is not None:
                return
            try:
                for job_id in self._waiting(self.max_concurrent - len(self._started)):
                    self._started.add(job_id)
                    self.executor.submit(self._run, job_id)
            except Exception as error:
                log_error("QUEUE", f"Could not look for waiting jobs: {error}")

    def _waiting(self, limit: int) -> List[int]:
        """The oldest jobs waiting to be started, at most `limit` of them. Call with the lock held."""
        if limit <= 0:
            return []
        db = SessionLocal()
        try:
            query = db.query(Job.id).filter(Job.status == JOB_STATUS_PENDING, Job.runner.isnot(None))
            if self._started:
                query = query.filter(Job.id.notin_(self._started))
            return [row[0] for row in query.order_by(Job.id).limit(limit)]
        finally:
            db.close()

    def _position(self, job_id: int) -> int:
        db = SessionLocal()
        try:
            return db.query(Job.id).filter(Job.status == JOB_STATUS_PENDING, Job.runner.isnot(None), Job.id <= job_id).count()
        except Exception:
            return 0
        finally:
            db.close()

    def _run(self, job_id: int) -> None:
        """One job on a pool thread, from its row."""
        ran = False

        def started() -> None:
            nonlocal ran
            ran = True
            log_debug("QUEUE", f"Job {job_id} started ({len(self._started)}/{self.max_concurrent} slots active)")

        try:
            if not run_job(job_id, started):
                log_debug("QUEUE", f"Job {job_id} skipped (cancelled before start)")
        finally:
            with self.lock:
                self._started.discard(job_id)
            clear_cancel(job_id)
            if ran:
                log_debug("QUEUE", f"Job {job_id} completed ({len(self._started)}/{self.max_concurrent} slots active)")
                _trim_process_memory()
            self.look()

    def cancel(self, db: Session, job_id: int) -> bool:
        """Stop a job that is still waiting. True when it was: it will never start. A job that has
        started is not touched here: it stops at one of its own checkpoints (JobCancelled)."""
        stopped = db.query(Job).filter(Job.id == job_id, Job.status == JOB_STATUS_PENDING).update(
            {"status": JOB_STATUS_CANCELLED, "runner": None, "args": None}, synchronize_session=False)
        db.commit()
        return bool(stopped)

    def shutdown(self, wait: bool = True, cancel_futures: bool = False) -> None:
        """Stop starting jobs. The ones still waiting keep their rows and start when the app is next up."""
        with self.lock:
            if self._is_shutdown:
                return
            self._is_shutdown = True
            executor = self.executor
        # Outside the lock: a job that is ending needs it, and wait=True waits for that job
        executor.shutdown(wait=wait, cancel_futures=cancel_futures)


# Global job queue manager
job_queue = JobQueueManager()
