"""
The job queue. The jobs table is the queue: a job waits as a 'pending' row that says what it
runs and with what, and the oldest waiting rows are started as slots come free, each in a
process of its own (core/job_process.py).
"""
import importlib
import inspect
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from sqlalchemy.orm import Session

from core.config import settings
from core.job_cancel import JobCancelled
from core.job_pipe import EXIT_NOT_WAITING
from core.job_process import JobProcess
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


CLOSE_OUT_TRIES = 3            # tries to close out the rows an ended process left unfinished
CLOSE_OUT_RETRY_SECONDS = 30   # between those tries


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


def _why_unfinished(code: Optional[int]) -> str:
    """Why a job is unfinished though its process has ended, from what the process ended with."""
    if code is None:
        return "The job's process could not be started"
    if code == 0:
        return "The job ended without saying how it went"
    if code < 0:
        return f"The job's process was ended before the job finished (signal {-code})"
    return f"The job's process ended before the job finished (exit code {code})"


def left_unfinished(job_id: int, alone: bool) -> List[int]:
    """The rows a job's ended process left unfinished: the job's own, and with `alone` (no
    other job's process is running, so no job can be) every row still 'running', which are
    the steps of a workflow that ended under them."""
    db = SessionLocal()
    try:
        left = db.query(Job.id).filter(Job.id == job_id, Job.status.in_(JOB_STATUSES_ACTIVE)).all()
        if alone:
            left += db.query(Job.id).filter(Job.id != job_id, Job.status == JOB_STATUS_RUNNING).order_by(Job.id).all()
        return [row[0] for row in left]
    finally:
        db.close()


def close_out_ended(job_id: int, code: Optional[int], left: List[int], *, stopped: bool, said: Tuple[str, ...] = ()) -> None:
    """A job's process has ended and left the rows `left` unfinished. Each one still unfinished
    ends as stopped when the user had asked the job to stop, and as failed otherwise. `said`
    is the last the process wrote outside its log."""
    db = SessionLocal()
    try:
        jobs = db.query(Job).filter(Job.id.in_(left), Job.status.in_(JOB_STATUSES_ACTIVE)).all()
        if not jobs:
            return
        jobs.sort(key=lambda job: left.index(job.id))
        why = _why_unfinished(code)
        for job in jobs:
            if stopped:
                finalize_job_cancelled(db, job.id)
            else:
                update_job_state(db, job, status=JOB_STATUS_FAILED, progress=100, error=why, completed_at=datetime.now(timezone.utc))
        ids = ", ".join(str(job.id) for job in jobs)
        if stopped:
            log_warning("QUEUE", f"Job {job_id} was stopped and its process is ended; marked cancelled: job {ids}", job_id=job_id)
            return
        log_error("QUEUE", f"{why}; marked failed: job {ids}", job_id=job_id)
        for line in said:
            log_error("QUEUE", f"Job {job_id}'s process said: {line}", job_id=job_id)
    finally:
        db.close()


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


def run_job(job_id: int) -> bool:
    """Run one waiting job from its row, on the calling thread. False when the row was no longer
    waiting, so nothing ran. A job that raises without closing out its row is closed out here,
    and what it raised goes on to the caller."""
    try:
        start = _claim(job_id)
        if start is None:
            return False
        job_func, args, kwargs = start
        job_func(*args, **kwargs)
        return True
    except BaseException as exc:
        _finalize_abandoned_job(job_id, exc)
        raise


class JobQueueManager:
    """Starts the jobs the table has waiting, a few at a time, each in a process of its own
    with a thread of the pool beside it."""

    def __init__(self, max_concurrent: Optional[int] = None, process: Callable[[int, Callable[[], None]], JobProcess] = JobProcess) -> None:
        if max_concurrent is None:
            max_concurrent = settings.max_concurrent_jobs
        self.max_concurrent = max_concurrent
        self.executor = self._create_executor()
        self.lock = threading.Lock()
        self._down = threading.Event()  # set when this queue is shut down; a queue started again has a new one
        self._process = process  # what makes a job's process
        # The jobs this queue has started and not yet seen end, each with its process
        self._started: Dict[int, JobProcess] = {}
        # The jobs whose process ended and whose rows could not be closed out: never started again
        self._unclosed: Set[int] = set()
        # Set in a job's own process, where nothing is started: told of each job queued there
        self._tell_app: Optional[Callable[[int], None]] = None

    def only_queues(self, tell_app: Callable[[int], None]) -> None:
        """For a job's own process: a job queued here is saved for the app to start, and
        `tell_app` is called with its id."""
        self._tell_app = tell_app

    def _create_executor(self) -> ThreadPoolExecutor:
        return ThreadPoolExecutor(max_workers=self.max_concurrent, thread_name_prefix="job_")

    def _ensure_executor_ready(self) -> None:
        if not self._down.is_set():
            return
        self.executor = self._create_executor()
        self._down = threading.Event()
        self._started = {}
        self._unclosed = set()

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
            if self._down.is_set() or self._tell_app is not None:
                return
            try:
                for job_id in self._waiting(self.max_concurrent - len(self._started)):
                    self._started[job_id] = self._process(job_id, self.look)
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
            if self._started or self._unclosed:
                query = query.filter(Job.id.notin_(self._unclosed.union(self._started)))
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
        """A pool thread beside one job's process, from its start to its end. The job keeps its
        slot until the rows its process left unfinished are closed out."""
        with self.lock:
            process = self._started.get(job_id)
            active = len(self._started)
            down = self._down
        if process is None:
            return
        log_debug("QUEUE", f"Job {job_id} started ({active}/{self.max_concurrent} slots active)")
        code: Optional[int] = None
        try:
            try:
                code = process.run()
            except Exception as error:
                log_error("QUEUE", f"Job {job_id}'s process could not be started: {error}", job_id=job_id)
            self._close_out(job_id, code, process, down)
        finally:
            with self.lock:
                if self._started.get(job_id) is process:
                    del self._started[job_id]
                active = len(self._started)
            what = "skipped (cancelled before start)" if code == EXIT_NOT_WAITING else f"completed ({active}/{self.max_concurrent} slots active)"
            log_debug("QUEUE", f"Job {job_id} {what}")
            self.look()

    def _close_out(self, job_id: int, code: Optional[int], process: JobProcess, down: threading.Event) -> None:
        """Close out the rows a job's ended process left unfinished. A queue that is shut down
        leaves them to the app's next start. Rows the database will not take are tried again,
        and after the last try this queue never starts the job again."""
        left: Optional[List[int]] = None
        for tries_left in range(CLOSE_OUT_TRIES - 1, -1, -1):
            try:
                with self.lock:
                    if down.is_set():
                        return
                    if left is None:
                        # No job starts under the lock: with no other job's process running, every row still 'running' was left by this one
                        left = left_unfinished(job_id, alone=len(self._started) == 1)
                if left:
                    close_out_ended(job_id, code, left, stopped=process.stop_asked, said=tuple(process.said))
                return
            except Exception as error:
                then = f"trying again in {CLOSE_OUT_RETRY_SECONDS}s" if tries_left else "left as it is until the app is next started"
                why = (str(error).splitlines() or [type(error).__name__])[0]
                log_error("QUEUE", f"Could not close out job {job_id} after its process ended ({then}): {why}", job_id=job_id)
                if tries_left:
                    down.wait(CLOSE_OUT_RETRY_SECONDS)
                else:
                    with self.lock:
                        self._unclosed.add(job_id)

    def cancel(self, db: Session, job_id: int) -> bool:
        """Stop a job that is still waiting. True when it was: it will never start. A job that has
        started is not touched here: see stop()."""
        stopped = db.query(Job).filter(Job.id == job_id, Job.status == JOB_STATUS_PENDING).update(
            {"status": JOB_STATUS_CANCELLED, "runner": None, "args": None}, synchronize_session=False)
        db.commit()
        return bool(stopped)

    def stop(self, job_id: int) -> None:
        """Ask a job that has started to stop at its next checkpoint (JobCancelled). Every job's
        process is told: a workflow's step has a row of its own and runs in the workflow's process."""
        with self.lock:
            running = list(self._started.values())
        for process in running:
            process.stop(job_id)

    def shutdown(self, wait: bool = True, cancel_futures: bool = False) -> None:
        """Stop starting jobs, and end the ones that run: their rows are closed out when the app
        is next up. The ones still waiting keep their rows and start then."""
        with self.lock:
            if self._down.is_set():
                return
            self._down.set()
            executor = self.executor
            running = list(self._started.values())
        for process in running:
            process.leave()
        # Outside the lock: a job that is ending needs it, and wait=True waits for that job
        executor.shutdown(wait=wait, cancel_futures=cancel_futures)


# Global job queue manager
job_queue = JobQueueManager()
