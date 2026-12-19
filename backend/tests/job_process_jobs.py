"""Stand-in jobs for the runner's tests. Each runs in a process of its own, started by
tests/job_process_launch.py, so this module is importable without pytest."""
import json
import os
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone

import plexapi

from core.app_timezone import get_app_timezone
from core.config import settings
from core.job_cancel import JobCancelled, check_cancelled
from core.job_queue import job_queue
from core.logging import LogTags, log_debug, log_error, log_info, log_section_start, log_warning
from database import SessionLocal
from models.job import Job, finalize_job_cancelled, update_job_state


def _end(job_id, status="completed", message="Done"):
    db = SessionLocal()
    try:
        update_job_state(db, db.query(Job).filter(Job.id == job_id).first(), status=status, progress=100, message=message, completed_at=datetime.now(timezone.utc))
    finally:
        db.close()


def _say(job_id, message):
    db = SessionLocal()
    try:
        update_job_state(db, db.query(Job).filter(Job.id == job_id).first(), message=message)
    finally:
        db.close()


def finishes(job_id):
    _end(job_id, message=f"ran in process {os.getpid()}")


def crashes(job_id):
    raise RuntimeError("rclone exploded")


def logs(job_id):
    log_section_start(LogTags.SYNC, "A section")
    log_info(LogTags.SYNC, "one • two ✓", drive="Solen")
    log_debug(LogTags.SYNC, "a debug line")
    log_warning(LogTags.SYNC, "a warning")
    log_error(LogTags.SYNC, "an error\nwith a second line {braces} and \"quotes\"")
    _end(job_id)


def prints(job_id):
    print("printed by the job", flush=True)
    subprocess.run([sys.executable, "-c", "print('printed by a program the job started')"], check=True)  # nosec B603
    _end(job_id)


def waits_for_a_stop(job_id, step_id, seconds):
    """Runs until it is asked to stop, or until `step_id` is when it has a step."""
    watched_id = job_id if step_id is None else step_id
    _say(job_id, f"waiting in process {os.getpid()}")
    deadline = time.monotonic() + seconds
    try:
        while time.monotonic() < deadline:
            check_cancelled(watched_id)
            time.sleep(0.02)
    except JobCancelled:
        db = SessionLocal()
        try:
            finalize_job_cancelled(db, job_id)
        finally:
            db.close()
        raise
    _end(job_id, message="nobody stopped it")


def never_looks(job_id, seconds):
    """A job with no checkpoint: only the end of its process ends it early."""
    _say(job_id, f"working in process {os.getpid()}")
    time.sleep(seconds)
    _end(job_id, message="ran to its end")


def queues_another(job_id, next_id):
    db = SessionLocal()
    try:
        job_queue.submit(finishes, next_id, next_id, db=db)
    finally:
        db.close()
    _end(job_id)


def says_what_it_runs_with(job_id):
    _end(job_id, message=json.dumps({
        "posters": str(settings.gdrive_dir),
        "artwork": str(settings.artwork_gdrive_dir),
        "debug": settings.debug,
        "timezone": str(get_app_timezone()),
        "plex": [plexapi.X_PLEX_IDENTIFIER, plexapi.BASE_HEADERS.get("X-Plex-Client-Identifier"), plexapi.BASE_HEADERS.get("X-Plex-Device-Name")],
    }))


def leaves_a_thread_running(job_id, seconds):
    threading.Thread(target=time.sleep, args=(seconds,)).start()
    _end(job_id)


JOBS = (finishes, crashes, logs, prints, waits_for_a_stop, never_looks, queues_another, says_what_it_runs_with, leaves_a_thread_running)
