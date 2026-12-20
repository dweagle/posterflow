"""A job can run in a process of its own. The runner takes one waiting job by its id, runs it with
the settings saved at that moment, hands its log lines to the app and takes the app's stops."""

import importlib
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest
from loguru import logger
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import core.job_queue as queue_module
from core import job_pipe
from core.config import settings
from core.job_queue import JobQueueManager, saved_args
from core.job_pipe import EXIT_APP_GONE, EXIT_NOT_WAITING
from core.logging import log_only_to, setup_logging
from core.process_setup import restore_storage_paths, saved_debug
from database import Base
from models.job import Job
from models.setting import Setting
from tests import job_process_jobs as jobs

BACKEND = Path(__file__).resolve().parent.parent


class _App:
    """What the app is to a job's process: the database, and the other end of its pipe."""

    def __init__(self, folder):
        self.folder = folder
        url = f"sqlite:///{folder / 'app.db'}"
        self.engine = create_engine(url, connect_args={"check_same_thread": False, "timeout": 30})
        Base.metadata.create_all(bind=self.engine, tables=[Job.__table__, Setting.__table__])
        self.db = sessionmaker(autocommit=False, autoflush=False, bind=self.engine)()
        self.env = {
            **os.environ,
            "DATABASE_URL": url,
            "CONFIG_DIR": str(folder),
            "LOGS_DIR": str(folder / "logs"),
            "LOG_FILE": str(folder / "logs" / "posterflow.log"),
            "GDRIVE_DIR": str(folder / "posters"),
        }
        self.started = []

    def waiting(self, job, *args, status="pending"):
        """A job row, queued with one of the stand-in jobs. Returns its id."""
        row = Job(job_type="sync_all", status="pending", progress=0, message="Queued")
        self.db.add(row)
        self.db.commit()
        row.runner, row.args, row.status = f"{job.__module__}:{job.__name__}", saved_args((row.id, *args), {}), status
        self.db.commit()
        return row.id

    def start(self, job_id, *, piped=True, program="tests.job_process_launch", **env):
        process = subprocess.Popen(  # nosec B603
            [sys.executable, "-m", program, str(job_id), *(["--piped"] if piped else [])],
            cwd=BACKEND, env={**self.env, **env}, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        self.started.append(process)
        return process

    def row(self, job_id):
        self.db.expire_all()
        return self.db.query(Job).filter(Job.id == job_id).one()

    def said(self, job_id, words, seconds=20):
        """Wait until the job's row message has `words` in it. Returns the message."""
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            message = self.row(job_id).message or ""
            if words in message:
                return message
            time.sleep(0.02)
        raise AssertionError(f"job {job_id} never said '{words}': {self.row(job_id).message!r}")

    def close(self):
        for process in self.started:
            if process.poll() is None:
                process.kill()
            process.wait(10)
            for end in (process.stdin, process.stdout, process.stderr):
                end.close()
        self.db.close()
        self.engine.dispose()


@pytest.fixture
def app(tmp_path):
    its_app = _App(tmp_path)
    yield its_app
    its_app.close()


def _ended(process, seconds=30):
    """Wait for a job's process to end by itself, the app's end of the pipe still open.
    Returns its exit code, what the pipe carried, and what it wrote to standard error."""
    code = process.wait(seconds)
    lines = process.stdout.read().decode().splitlines()
    return code, [job_pipe.read(line) for line in lines], process.stderr.read().decode()


# --- one job, by its id ---

def test_a_waiting_job_runs_in_a_process_of_its_own_and_its_row_says_how_it_ended(app):
    job_id = app.waiting(jobs.finishes)

    code, said, errors = _ended(app.start(job_id))

    row = app.row(job_id)
    assert (code, said, errors) == (0, [], "")
    assert row.status == "completed" and (row.runner, row.args) == (None, None)
    ran_in = int(row.message.rsplit(" ", 1)[1])
    assert ran_in != os.getpid()


def test_the_runner_starts_as_a_program_of_its_own(app):
    code, said, errors = _ended(app.start(424242, program="core.job_runner"))
    assert (code, said, errors) == (EXIT_NOT_WAITING, [], "")


@pytest.mark.parametrize("status", ["cancelled", "running", "completed"])
def test_a_row_that_is_not_waiting_runs_nothing(app, status):
    job_id = app.waiting(jobs.finishes, status=status)

    code, said, errors = _ended(app.start(job_id))

    assert (code, said, errors) == (EXIT_NOT_WAITING, [], "")
    assert (app.row(job_id).status, app.row(job_id).message) == (status, "Queued")


def test_a_job_that_raises_is_closed_out_as_failed(app):
    job_id = app.waiting(jobs.crashes)

    code, said, errors = _ended(app.start(job_id))

    row = app.row(job_id)
    assert code == 1
    assert errors.startswith("Traceback") and errors.rstrip().endswith("RuntimeError: rclone exploded")  # where it raised, for the console
    assert (row.status, row.error, row.runner) == ("failed", "rclone exploded", None)
    assert [value["level"] for _kind, value in said] == ["WARNING"] and "raised RuntimeError" in said[0][1]["message"]


def test_a_thread_the_job_left_running_does_not_keep_its_process(app):
    job_id = app.waiting(jobs.leaves_a_thread_running, 120)

    started = time.monotonic()
    code, _said, _errors = _ended(app.start(job_id, LEFTOVER_THREAD_SECONDS="0.5"))

    assert code == 0 and time.monotonic() - started < 30
    assert app.row(job_id).status == "completed"


# --- with the settings saved when it starts ---

def test_the_job_runs_with_the_settings_that_are_saved_when_it_starts(app):
    for key, value in (("gdrive_storage_path", "/somewhere/posters"), ("artwork_gdrive_storage_path", " /somewhere/artwork "),
                       ("debug_enabled", "true"), ("timezone", "Asia/Tokyo")):
        app.db.add(Setting(key=key, value=value))
    app.db.commit()
    job_id = app.waiting(jobs.says_what_it_runs_with)

    assert _ended(app.start(job_id))[0] == 0

    assert json.loads(app.row(job_id).message) == {
        "posters": "/somewhere/posters", "artwork": "/somewhere/artwork", "debug": True, "timezone": "Asia/Tokyo",
        "plex": ["posterflow", "posterflow", "Posterflow"],
    }


def test_with_nothing_saved_the_job_runs_with_what_the_app_starts_with(app):
    job_id = app.waiting(jobs.says_what_it_runs_with)

    assert _ended(app.start(job_id, DEBUG="false"))[0] == 0

    runs_with = json.loads(app.row(job_id).message)
    assert (runs_with["posters"], runs_with["debug"]) == (str(app.folder / "posters"), False)
    assert runs_with["plex"] == ["posterflow", "posterflow", "Posterflow"]


def test_the_saved_folders_are_applied_and_a_blank_one_is_not_custom(test_db, monkeypatch):
    monkeypatch.setattr(settings, "gdrive_dir", Path("/default/posters"))
    monkeypatch.setattr(settings, "artwork_gdrive_dir", Path("/default/artwork"))
    assert restore_storage_paths(test_db) == (False, False)

    test_db.add(Setting(key="gdrive_storage_path", value="  /mine/posters "))
    test_db.add(Setting(key="artwork_gdrive_storage_path", value="   "))
    test_db.commit()

    assert restore_storage_paths(test_db) == (True, False)
    assert (settings.gdrive_dir, settings.artwork_gdrive_dir) == (Path("/mine/posters"), Path("/default/artwork"))


@pytest.mark.parametrize("saved, switch", [(None, None), ("true", True), (" TRUE ", True), ("false", False), ("", False)])
def test_the_saved_debug_switch_is_read_the_way_the_app_reads_it(test_db, saved, switch):
    if saved is not None:
        test_db.add(Setting(key="debug_enabled", value=saved))
        test_db.commit()
    assert saved_debug(test_db) is switch


def test_the_web_app_and_a_jobs_process_take_their_plex_identity_from_one_place():
    import plexapi

    importlib.import_module("main")   # the web app pins it as it loads

    assert plexapi.X_PLEX_IDENTIFIER == "posterflow" and plexapi.BASE_HEADERS["X-Plex-Client-Identifier"] == "posterflow"
    sets_it = [
        path.relative_to(BACKEND).as_posix() for path in BACKEND.rglob("*.py")
        if not {".venv", "tests"} & set(path.relative_to(BACKEND).parts) and "X_PLEX_IDENTIFIER =" in path.read_text()
    ]
    assert sets_it == ["core/process_setup.py"]


# --- its log lines go to the app ---

def test_every_line_the_job_logs_reaches_the_app_through_the_pipe_in_order(app):
    job_id = app.waiting(jobs.logs)
    before = time.time()

    code, said, errors = _ended(app.start(job_id))

    assert code == 0 and errors == ""
    assert all(kind == job_pipe.LOG for kind, _line in said)
    lines = [line for _kind, line in said]
    assert [(line["level"], line["message"], line["structural"], line["raw"]) for line in lines] == [
        ("INFO", "\n", True, True),
        ("INFO", "=" * 80, True, False),
        ("INFO", "[  SYNC   ] ▶ A section", False, False),
        ("INFO", "=" * 80, True, False),
        ("INFO", "[  SYNC   ] • one • two ✓", False, False),
        ("DEBUG", "[  SYNC   ] ◆ a debug line", False, False),
        ("WARNING", "[  SYNC   ] ⚠ a warning", False, False),
        ("ERROR", "[  SYNC   ] ✗ an error\nwith a second line {braces} and \"quotes\"", False, False),
    ]
    assert all(before - 1 <= line["time"] <= time.time() + 1 for line in lines)
    assert not (app.folder / "logs" / "posterflow.log").exists()   # the app writes the main log, not the job's process


def test_what_the_job_prints_stays_out_of_the_pipe(app):
    job_id = app.waiting(jobs.prints)

    code, said, errors = _ended(app.start(job_id))

    assert (code, said) == (0, [])
    assert errors.splitlines() == ["printed by the job", "printed by a program the job started"]


def test_a_line_from_the_job_reads_back_as_it_was_logged():
    reading, writing = os.pipe()
    pipe = job_pipe.JobPipe(writing)
    try:
        log_only_to(pipe.log, job_pipe.LOG_FORMAT)
        logger.bind(log_structural=True).opt(raw=True).info("\n")
        logger.bind(drive="Solen").warning("[ RCLONE  ] ⚠ slow")
        pipe.queued(41)
    finally:
        setup_logging()
        os.close(writing)
    with os.fdopen(reading, "rb") as read_end:
        sent = read_end.read().splitlines(keepends=True)

    assert len(sent) == 3 and all(line.endswith(b"\n") for line in sent)
    said = [job_pipe.read(line.decode()) for line in sent]
    assert [kind for kind, _value in said] == [job_pipe.LOG, job_pipe.LOG, job_pipe.QUEUED]
    assert (said[0][1]["message"], said[0][1]["raw"], said[0][1]["structural"]) == ("\n", True, True)
    assert (said[1][1]["level"], said[1][1]["message"], said[1][1]["raw"], said[1][1]["structural"]) == ("WARNING", "[ RCLONE  ] ⚠ slow", False, False)
    assert said[2][1] == 41


@pytest.mark.parametrize("line", ["", "printed by something", "[1, 2]", '{"log": "text"}', '{"queued": "7"}', '{"queued": true}',
                                  '{"queued": 7, "log": {}}', '{"other": 1}', '{"log": {"message": "no level"}}'])
def test_a_line_that_is_not_the_pipes_says_nothing(line):
    assert job_pipe.read(line) is None


def test_a_job_whose_app_has_stopped_reading_goes_on_without_it():
    reading, writing = os.pipe()
    os.close(reading)
    pipe = job_pipe.JobPipe(writing)
    try:
        pipe.queued(7)
        pipe.queued(8)
    finally:
        os.close(writing)


# --- the app's stops ---

def test_the_app_can_stop_the_job_and_a_stop_for_another_job_is_not_its_own(app):
    job_id = app.waiting(jobs.waits_for_a_stop, None, 60)
    process = app.start(job_id)
    runs_in = int(app.said(job_id, "waiting in process").rsplit(" ", 1)[1])
    assert f"posterflow job {job_id}" in Path(f"/proc/{runs_in}/cmdline").read_text()

    process.stdin.write(b"nonsense\n" + job_pipe.stop_line(job_id + 1))
    process.stdin.flush()
    process.send_signal(signal.SIGINT)   # a Ctrl-C in the app's terminal reaches its job processes too
    time.sleep(0.5)
    assert process.poll() is None and app.row(job_id).status == "running"

    process.stdin.write(job_pipe.stop_line(job_id))
    process.stdin.flush()

    code, _said, errors = _ended(process)
    assert (code, errors) == (0, "")
    assert (app.row(job_id).status, app.row(job_id).message) == ("cancelled", "Stopped by user")


def test_a_stop_for_a_workflows_step_reaches_the_process_that_runs_it(app):
    step_id = 9001
    job_id = app.waiting(jobs.waits_for_a_stop, step_id, 60)
    process = app.start(job_id)
    app.said(job_id, "waiting in process")

    process.stdin.write(job_pipe.stop_line(step_id))
    process.stdin.flush()

    assert _ended(process)[0] == 0
    assert app.row(job_id).status == "cancelled"


def test_a_stop_can_arrive_in_pieces_or_several_at_once():
    assert job_pipe.stop_asked(job_pipe.stop_line(12)) == 12
    assert [job_pipe.stop_asked(line) for line in (b"stop", b"stop twelve", b"stop 1 2", b"halt 12", b"", b"stop -3")] == [None] * 6


def test_the_jobs_process_ends_with_the_app_and_its_row_is_left_for_the_next_start(app):
    job_id = app.waiting(jobs.never_looks, 120)
    process = app.start(job_id)
    app.said(job_id, "working in process")

    gone = time.monotonic()
    process.stdin.close()

    assert process.wait(20) == EXIT_APP_GONE
    assert time.monotonic() - gone < 10
    assert app.row(job_id).status == "running"


# --- a job that queues a job ---

def test_a_job_queued_by_the_job_is_left_for_the_app_and_the_app_is_told(app):
    next_id = app.waiting(jobs.finishes)
    app.db.query(Job).filter(Job.id == next_id).update({"runner": None, "args": None})
    app.db.commit()
    job_id = app.waiting(jobs.queues_another, next_id)

    code, said, errors = _ended(app.start(job_id))

    assert (code, errors) == (0, "")
    assert said == [(job_pipe.QUEUED, next_id)]
    queued = app.row(next_id)
    assert (queued.status, queued.runner, json.loads(queued.args)) == ("pending", "tests.job_process_jobs:finishes", {"args": [next_id], "kwargs": {}})
    assert app.row(job_id).status == "completed"


def test_a_queue_that_only_queues_saves_the_job_and_starts_nothing(test_db, monkeypatch):
    monkeypatch.setattr(queue_module, "RUNNERS", queue_module.RUNNERS | {"tests.job_process_jobs:finishes"})
    queue = JobQueueManager()
    started, told = [], []
    monkeypatch.setattr(queue.executor, "submit", lambda *call: started.append(call))
    queue.only_queues(told.append)
    row = Job(job_type="sync_all", status="pending", progress=0, message="Queued")
    test_db.add(row)
    test_db.commit()
    monkeypatch.setattr(queue, "_waiting", lambda limit: [row.id])

    queue.submit(jobs.finishes, row.id, row.id, db=test_db)
    queue.start()
    queue.look()

    assert (told, started, queue._started) == ([row.id], [], {})
    assert (row.status, row.runner) == ("pending", "tests.job_process_jobs:finishes")


# --- by hand ---

def test_by_hand_the_lines_go_to_the_terminal(app):
    job_id = app.waiting(jobs.logs)

    code, said, errors = _ended(app.start(job_id, piped=False))

    assert (code, said) == (0, [])
    lines = errors.splitlines()
    assert any(line.endswith("│ INFO    │ [  SYNC   ] • one • two ✓") for line in lines)
    assert any(line.endswith("│ DEBUG   │ [  SYNC   ] ◆ a debug line") for line in lines)
    assert app.row(job_id).status == "completed"


def test_by_hand_an_interrupt_stops_the_job_at_its_next_checkpoint(app):
    job_id = app.waiting(jobs.waits_for_a_stop, None, 60)
    process = app.start(job_id, piped=False)
    app.said(job_id, "waiting in process")
    process.stdin.close()   # by hand nothing is listened to here: the job goes on
    time.sleep(0.3)
    assert process.poll() is None

    process.send_signal(signal.SIGINT)

    assert process.wait(20) == 0
    assert (app.row(job_id).status, app.row(job_id).message) == ("cancelled", "Stopped by user")
