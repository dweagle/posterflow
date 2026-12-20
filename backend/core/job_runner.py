"""Runs one waiting job, by its id, in a process of its own.

    python -m core.job_runner <job id>           by hand: its log lines go to the terminal, Ctrl-C stops it
    python -m core.job_runner <job id> --piped   started by the app: see core/job_pipe.py

The job is whatever its row says, run with the settings saved when this process starts. How the
job ended is on its row, and how the process ends is in core/job_pipe.py.
"""
import argparse
import os
import signal
import sys
import threading
import traceback
from typing import List, Optional

from core.app_timezone import restore_saved_timezone
from core.config import settings
from core.job_cancel import JobCancelled, request_cancel
from core.job_pipe import EXIT_APP_GONE, EXIT_NOT_WAITING, LOG_FORMAT, JobPipe, stop_asked
from core.job_queue import job_queue, run_job
from core.logging import log_only_to
from core.process_setup import pin_plex_client_identity, restore_storage_paths, saved_debug, set_process_name
from database import SessionLocal

LEFTOVER_THREAD_SECONDS = 10


def _own_standard_output() -> int:
    """Keep this process's standard output for the pipe alone: whatever else writes to it from
    here on, a print or a program this job starts, lands on standard error instead.
    Returns the descriptor the pipe writes to."""
    sys.stdout.flush()
    out = os.dup(sys.stdout.fileno())
    os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
    return out


def _end_with_the_app() -> None:
    """The app's end closed: this process ends at once, and the job's row stays as it is for the
    app to close out. Started by the app it leads a process group of its own, and the programs
    the job started end with it."""
    if os.getpgrp() == os.getpid():
        os.killpg(0, signal.SIGTERM)
    os._exit(EXIT_APP_GONE)


def _listen(app: int) -> None:
    """What the app says: a job to stop, flagged for its next checkpoint, or nothing more.
    Read straight from the descriptor: a thread waiting inside sys.stdin breaks Python's own exit."""
    unread = b""
    while True:
        try:
            said = os.read(app, 4096)
        except OSError:
            said = b""
        if not said:
            _end_with_the_app()
        *lines, unread = (unread + said).split(b"\n")
        for line in lines:
            job_id = stop_asked(line)
            if job_id is not None:
                request_cancel(job_id)


def _stop_on_interrupt(job_id: int) -> None:
    """By hand: the first Ctrl-C asks the job to stop at its next checkpoint, a second one ends the process."""
    def asked(_signal: int, _frame: object) -> None:
        signal.signal(signal.SIGINT, signal.SIG_DFL)
        request_cancel(job_id)

    signal.signal(signal.SIGINT, asked)


def _end_within(seconds: float, code: int) -> None:
    """The job has ended, and so does this process: a thread the job left running gets this long."""
    ending = threading.Timer(seconds, os._exit, (code,))
    ending.daemon = True
    ending.start()


def _apply_saved_settings() -> None:
    """The settings the app applies when it starts, as they are saved now."""
    db = SessionLocal()
    try:
        restore_storage_paths(db)
        debug = saved_debug(db)
        if debug is not None:
            settings.debug = debug
        restore_saved_timezone(db)
    finally:
        db.close()


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m core.job_runner", description="Run one waiting Posterflow job by its id.")
    parser.add_argument("job_id", type=int)
    parser.add_argument("--piped", action="store_true", help="started by the app: log lines go out as the pipe's lines, stops come in on standard input")
    args = parser.parse_args(argv)
    job_id = args.job_id

    if args.piped:
        pipe = JobPipe(_own_standard_output())
        log_only_to(pipe.log, LOG_FORMAT)
        # The app stops its job processes itself; a Ctrl-C in its terminal reaches them too
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        job_queue.only_queues(pipe.queued)
        threading.Thread(target=_listen, args=(sys.stdin.fileno(),), daemon=True, name="job_pipe").start()
    else:
        log_only_to(sys.stderr, colorize=sys.stderr.isatty())
        _stop_on_interrupt(job_id)
        job_queue.only_queues(lambda _queued_id: None)

    set_process_name(f"posterflow job {job_id}")
    pin_plex_client_identity()
    _apply_saved_settings()

    try:
        code = 0 if run_job(job_id) else EXIT_NOT_WAITING
    except JobCancelled:
        code = 0
    except Exception:
        traceback.print_exc()
        code = 1
    _end_within(LEFTOVER_THREAD_SECONDS, code)
    return code


if __name__ == "__main__":
    sys.exit(main())
