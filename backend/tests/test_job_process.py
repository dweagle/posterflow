"""The queue runs each job in a process of its own: it writes the lines the job logs as the app's
own, passes on a Stop and ends a job that does not stop, and closes out a job whose process ended
before the job did. The jobs here are the stand-ins of tests/job_process_jobs.py, each in a real process."""

import os
import signal
import subprocess  # nosec B404
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

import pytest
from loguru import logger

import core.job_process as process_module
import core.job_queue as queue_module
from core.job_process import JobProcess, _Lines
from core.job_queue import JobQueueManager, close_out_unfinished_jobs
from models.job import Job
from sqlalchemy.orm import sessionmaker
from test_job_runner import _App
from tests import job_process_jobs as jobs

BACKEND = Path(__file__).resolve().parent.parent
TEST_RUNNER = (sys.executable, "-m", "tests.job_process_launch")


@pytest.fixture
def app(tmp_path, monkeypatch):
    """The app as a job's process sees it, and this test's process as the app: the queue here
    reads and writes the same database, and starts the runner that knows the stand-in jobs."""
    its_app = _App(tmp_path)
    for name in ("DATABASE_URL", "CONFIG_DIR", "LOGS_DIR", "LOG_FILE", "GDRIVE_DIR"):
        monkeypatch.setenv(name, its_app.env[name])
    monkeypatch.setattr(process_module, "RUNNER", TEST_RUNNER)
    monkeypatch.setattr(queue_module, "SessionLocal", sessionmaker(autocommit=False, autoflush=False, bind=its_app.engine))
    monkeypatch.setattr(queue_module, "RUNNERS", queue_module.RUNNERS | {f"{job.__module__}:{job.__name__}" for job in jobs.JOBS})
    its_app.queues = []
    yield its_app
    for queue in its_app.queues:
        queue.shutdown(wait=True)
    its_app.close()


def _queue(app, slots=1):
    queue = JobQueueManager(max_concurrent=slots)
    app.queues.append(queue)
    return queue


def _row(app, **fields):
    row = Job(job_type="sync_all", status="pending", progress=0, message="Queued", **fields)
    app.db.add(row)
    app.db.commit()
    return row.id


def _queued(app, queue, job, *args):
    """Queue one of the stand-in jobs. Returns its id."""
    job_id = _row(app)
    queue.submit(job, job_id, job_id, *args, db=app.db)
    return job_id


def _until(holds, seconds=30, what="it"):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if holds():
            return
        time.sleep(0.02)
    raise AssertionError(f"{what} did not happen within {seconds}s")


def _ended(app, job_id, seconds=30):
    """Wait until the job's row says it has ended. Returns the row."""
    _until(lambda: app.row(job_id).status in ("completed", "failed", "cancelled"), seconds, f"job {job_id} ending")
    return app.row(job_id)


def _idle(queue, seconds=30):
    _until(lambda: not queue._started, seconds, "the queue going idle")


def _gone(pid):
    """Is the process gone? One that has ended and waits to be collected counts as gone."""
    try:
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] == "Z"
    except (FileNotFoundError, ProcessLookupError):
        return True


def _pid_in(message):
    return int(message.rsplit(" ", 1)[1])


@pytest.fixture
def logged():
    """What the app logs while the test runs: (level, message) of each line, as its writers get it."""
    lines = []
    sink = logger.add(lambda message: lines.append((message.record["level"].name, message.record["message"])), level="DEBUG", format="{message}")
    yield lines
    logger.remove(sink)


def _queue_lines(logged, job_id):
    return [message.split("] ", 1)[1][2:] for _level, message in logged if "QUEUE" in message and f"ob {job_id}" in message]


# --- a job in a process of its own ---

def test_a_queued_job_runs_in_a_process_of_its_own(app, logged):
    queue = _queue(app)
    job_id = _queued(app, queue, jobs.finishes)

    row = _ended(app, job_id)
    _idle(queue)

    assert row.status == "completed" and _pid_in(row.message) != os.getpid()
    assert _gone(_pid_in(row.message))
    assert _queue_lines(logged, job_id) == [f"Job {job_id} started (1/1 slots active)", f"Job {job_id} completed (0/1 slots active)"]


def test_jobs_run_one_after_another_each_in_a_process_of_its_own(app):
    queue = _queue(app)
    ids = [_queued(app, queue, jobs.finishes) for _ in range(3)]

    rows = [_ended(app, job_id) for job_id in ids]

    assert len({_pid_in(row.message) for row in rows}) == 3
    assert [row.completed_at for row in rows] == sorted(row.completed_at for row in rows)


def test_with_more_slots_jobs_run_side_by_side(app):
    queue = _queue(app, slots=2)
    first, second = _queued(app, queue, jobs.waits_for_a_stop, None, 60), _queued(app, queue, jobs.waits_for_a_stop, None, 60)

    app.said(first, "waiting in process")
    app.said(second, "waiting in process")
    assert sorted(queue._started) == [first, second]
    for job_id in (first, second):
        queue.stop(job_id)

    assert [_ended(app, job_id).status for job_id in (first, second)] == ["cancelled", "cancelled"]


def test_a_job_queued_by_a_job_is_started_once_that_job_has_ended(app):
    queue = _queue(app)
    next_id = _row(app)
    job_id = _queued(app, queue, jobs.queues_another, next_id)

    first, then = _ended(app, job_id), _ended(app, next_id)

    assert (first.status, then.status) == ("completed", "completed")
    assert _pid_in(then.message) != os.getpid() and then.completed_at >= first.completed_at


def test_a_job_queued_by_a_job_starts_at_once_when_a_slot_is_free(app):
    queue = _queue(app, slots=2)
    next_id = _row(app)
    job_id = _queued(app, queue, jobs.queues_another_and_waits, next_id, 60)

    then = _ended(app, next_id)

    assert then.status == "completed" and app.row(job_id).status == "running"  # the job that queued it is still going
    queue.stop(job_id)
    assert _ended(app, job_id).status == "cancelled"


# --- the lines a job logs ---

def test_the_lines_a_job_logs_are_written_as_the_apps_own_in_order(app, logged):
    queue = _queue(app)
    job_id = _queued(app, queue, jobs.logs)
    _ended(app, job_id)
    _idle(queue)

    from_the_job = [(level, message) for level, message in logged if "QUEUE" not in message]
    assert from_the_job == [
        ("INFO", "\n"),
        ("INFO", "=" * 80),
        ("INFO", "[  SYNC   ] ▶ A section"),
        ("INFO", "=" * 80),
        ("INFO", "[  SYNC   ] • one • two ✓"),
        ("DEBUG", "[  SYNC   ] ◆ a debug line"),
        ("WARNING", "[  SYNC   ] ⚠ a warning"),
        ("ERROR", "[  SYNC   ] ✗ an error\nwith a second line {braces} and \"quotes\""),
    ]


def test_a_jobs_lines_are_there_to_read_while_it_still_runs(app, logged):
    queue = _queue(app)
    job_id = _queued(app, queue, jobs.logs_and_waits, 60)

    _until(lambda: ("INFO", f"[  SYNC   ] • job {job_id} has begun") in logged, what="the job's first line")
    assert app.row(job_id).status == "running"

    queue.stop(job_id)
    assert _ended(app, job_id).status == "cancelled"


def test_every_line_of_a_job_that_logs_a_great_many_arrives_in_order(app, logged):
    queue = _queue(app)
    job_id = _queued(app, queue, jobs.logs_many, 20000)
    _ended(app, job_id, seconds=60)
    _idle(queue)

    assert [message for _level, message in logged if "line " in message] == [f"[  SYNC   ] ◆ line {number} of job {job_id}" for number in range(20000)]


def _written(line):
    """What the app's writers get for one line a job sent: (text as the log file has it, the record)."""
    got = []
    sink = logger.add(lambda message: got.append((str(message), message.record)), level="DEBUG", format="{time:YY/MM/DD HH:mm:ss} | {level: <7} | {message}")
    try:
        _Lines().write(line)
    finally:
        logger.remove(sink)
    assert len(got) == 1
    return got[0]


def test_a_line_carries_the_time_the_job_logged_it_not_the_time_the_app_wrote_it():
    an_hour_ago = time.time() - 3600
    text, record = _written({"time": an_hour_ago, "level": "WARNING", "message": "[  SYNC   ] ⚠ slow", "structural": False, "raw": False})

    assert record["time"].timestamp() == pytest.approx(an_hour_ago, abs=0.001)
    assert text == f"{datetime.fromtimestamp(an_hour_ago).strftime('%y/%m/%d %H:%M:%S')} | WARNING | [  SYNC   ] ⚠ slow\n"
    assert record["extra"].get("log_structural") is None


def test_a_separator_and_a_blank_line_are_written_as_the_job_logged_them():
    _text, record = _written({"time": time.time(), "level": "INFO", "message": "=" * 80, "structural": True, "raw": False})
    assert record["extra"]["log_structural"] is True

    text, record = _written({"time": time.time(), "level": "INFO", "message": "\n", "structural": True, "raw": True})
    assert text == "\n" and record["extra"]["log_structural"] is True  # raw: no time in front of it


@pytest.mark.parametrize("line, level", [
    ({"level": "NOTICE", "message": "from a newer runner"}, "INFO"),
    ({"level": "ERROR", "message": "no time on it", "time": "soon"}, "ERROR"),
    ({"level": "INFO", "message": "a time that is no time", "time": True}, "INFO"),
], ids=["a level the app does not have", "a time that is text", "a time that is a yes"])
def test_a_line_the_app_cannot_place_is_still_written(line, level):
    before = time.time()
    _text, record = _written(line)
    assert (record["level"].name, record["message"]) == (level, line["message"])
    assert before - 1 <= record["time"].timestamp() <= time.time() + 1


def test_what_a_job_prints_goes_where_the_apps_own_prints_go_and_not_into_its_log(app, logged, capsys):
    queue = _queue(app)
    job_id = _queued(app, queue, jobs.prints)
    _ended(app, job_id)
    _idle(queue)

    printed = capsys.readouterr().err
    assert "printed by the job\n" in printed and "printed by a program the job started\n" in printed
    assert not [message for _level, message in logged if "printed" in message]


# --- Stop ---

def test_a_stop_reaches_the_job_which_ends_as_stopped_by_itself(app, logged):
    queue = _queue(app)
    job_id = _queued(app, queue, jobs.waits_for_a_stop, None, 60)
    pid = _pid_in(app.said(job_id, "waiting in process"))

    queue.stop(job_id)

    row = _ended(app, job_id)
    _idle(queue)
    assert (row.status, row.message) == ("cancelled", "Stopped by user") and _gone(pid)
    assert not [message for level, message in logged if level in ("WARNING", "ERROR")]  # it stopped by itself: nothing was ended


def test_a_stop_for_a_workflows_step_reaches_the_process_that_runs_it(app):
    queue = _queue(app)
    step_id = _row(app)
    job_id = _queued(app, queue, jobs.waits_for_a_stop, step_id, 60)
    app.said(job_id, "waiting in process")
    process = queue._started[job_id]

    queue.stop(step_id)

    assert _ended(app, job_id).status == "cancelled"
    assert process.stop_asked is False  # its own job was not the one asked: nothing waits to end the process


def test_a_stop_asked_before_the_process_is_up_is_passed_on_once_it_is(app):
    job_id = app.waiting(jobs.waits_for_a_stop, None, 60)
    process = JobProcess(job_id, lambda: None)

    process.stop(job_id)
    code = process.run()

    assert code == 0 and app.row(job_id).status == "cancelled"


def test_a_job_that_does_not_stop_has_its_process_ended_and_ends_as_stopped(app, logged, monkeypatch):
    monkeypatch.setattr(process_module, "STOP_GRACE_SECONDS", 0.5)
    queue = _queue(app)
    job_id = _queued(app, queue, jobs.never_looks, 120)
    next_id = _queued(app, queue, jobs.finishes)
    pid = _pid_in(app.said(job_id, "working in process"))

    asked = time.monotonic()
    queue.stop(job_id)
    row = _ended(app, job_id)

    assert 0.4 <= time.monotonic() - asked < 10 and _gone(pid)
    assert (row.status, row.message, row.error) == ("cancelled", "Stopped by user", None)
    assert _ended(app, next_id).status == "completed"  # the queue goes on
    _idle(queue)
    assert [message.split("] ", 1)[1][2:] for level, message in logged if level == "WARNING"] == [
        f"Job {job_id} did not stop within 0.5s of being asked, so its process is ended",
        f"Job {job_id} was stopped and its process is ended; marked cancelled: job {job_id}",
    ]


def test_a_job_that_stops_in_time_is_not_ended(app, monkeypatch):
    monkeypatch.setattr(process_module, "STOP_GRACE_SECONDS", 1.0)
    ended = []
    monkeypatch.setattr(JobProcess, "_end", lambda self: ended.append(self.job_id))
    queue = _queue(app)
    job_id = _queued(app, queue, jobs.waits_for_a_stop, None, 60)
    app.said(job_id, "waiting in process")

    queue.stop(job_id)
    queue.stop(job_id)  # asked twice: one wait, not two

    assert _ended(app, job_id).status == "cancelled"
    _idle(queue)
    time.sleep(1.3)
    assert ended == []  # the wait was called off when the process ended


def test_the_programs_a_job_started_are_ended_with_its_process(app, monkeypatch):
    monkeypatch.setattr(process_module, "STOP_GRACE_SECONDS", 0.3)
    queue = _queue(app)
    job_id = _queued(app, queue, jobs.starts_a_program, 120)
    program = _pid_in(app.said(job_id, "started program"))
    assert not _gone(program)

    queue.stop(job_id)

    assert _ended(app, job_id).status == "cancelled"
    _until(lambda: _gone(program), 10, "the job's program ending")


def test_a_process_that_takes_no_notice_of_being_ended_is_killed(app, monkeypatch):
    monkeypatch.setattr(process_module, "STOP_GRACE_SECONDS", 0.3)
    monkeypatch.setattr(process_module, "KILL_GRACE_SECONDS", 0.5)
    signals = []
    kill = os.killpg

    def deaf_to_the_first(pid, how):
        signals.append(how)
        if how != signal.SIGTERM:
            kill(pid, how)

    monkeypatch.setattr(process_module.os, "killpg", deaf_to_the_first)
    queue = _queue(app)
    job_id = _queued(app, queue, jobs.never_looks, 120)
    pid = _pid_in(app.said(job_id, "working in process"))

    queue.stop(job_id)

    assert _ended(app, job_id).status == "cancelled" and _gone(pid)
    assert signals == [signal.SIGTERM, signal.SIGKILL]


# --- a process that ends before its job does ---

@pytest.mark.parametrize("how, why", [
    (7, "The job's process ended before the job finished (exit code 7)"),
    (-signal.SIGKILL, "The job's process was ended before the job finished (signal 9)"),
], ids=["it exits", "it is killed"])
def test_a_job_whose_process_dies_is_failed_with_what_it_last_said_and_the_next_job_runs(app, logged, how, why):
    queue = _queue(app)
    job_id = _queued(app, queue, jobs.dies, how)
    next_id = _queued(app, queue, jobs.finishes)

    row = _ended(app, job_id)

    assert (row.status, row.error, row.progress) == ("failed", why, 100)
    assert row.completed_at is not None and (row.runner, row.args) == (None, None)
    assert _ended(app, next_id).status == "completed"
    _idle(queue)
    assert [message.split("] ", 1)[1][2:] for level, message in logged if level == "ERROR"] == [
        f"{why}; marked failed: job {job_id}",
        f"Job {job_id}'s process said: its last words",
    ]


def test_a_job_that_returns_without_closing_out_its_row_is_failed(app):
    queue = _queue(app)
    job_id = _queued(app, queue, jobs.returns)

    row = _ended(app, job_id)

    assert (row.status, row.error) == ("failed", "The job ended without saying how it went")


def test_the_step_a_workflow_left_running_is_closed_out_when_its_process_dies(app):
    queue = _queue(app)
    step_id = _row(app)
    job_id = _queued(app, queue, jobs.dies_under_its_step, step_id)

    why = "The job's process was ended before the job finished (signal 9)"
    assert [(row.status, row.error) for row in (_ended(app, job_id), _ended(app, step_id))] == [("failed", why), ("failed", why)]


def test_a_job_that_raises_is_failed_by_its_own_process_and_not_a_second_time(app, logged):
    queue = _queue(app)
    job_id = _queued(app, queue, jobs.crashes)

    row = _ended(app, job_id)
    _idle(queue)

    assert (row.status, row.error) == ("failed", "rclone exploded")
    assert [level for level, message in logged if f"ob {job_id}" in message and level in ("WARNING", "ERROR")] == ["WARNING"]  # the runner's own line, through the pipe


def test_a_runner_that_ends_at_once_fails_the_job_with_what_it_said_and_is_not_started_again(app, logged, monkeypatch):
    monkeypatch.setattr(process_module, "RUNNER", (sys.executable, "-c", "import sys; sys.stderr.write('No module named core.job_runner\\n'); sys.exit(2)"))
    queue = _queue(app)
    job_id = _queued(app, queue, jobs.finishes)

    row = _ended(app, job_id)
    _idle(queue)

    assert (row.status, row.error) == ("failed", "The job's process ended before the job finished (exit code 2)")
    assert _queue_lines(logged, job_id)[0] == f"Job {job_id} started (1/1 slots active)"
    assert _queue_lines(logged, job_id).count(f"Job {job_id} started (1/1 slots active)") == 1
    assert ("ERROR", f"[  QUEUE  ] ✗ Job {job_id}'s process said: No module named core.job_runner") in logged


def test_a_runner_that_cannot_be_started_fails_the_job_and_the_next_one_too_not_the_queue(app, logged, monkeypatch):
    monkeypatch.setattr(process_module, "RUNNER", ("/no/such/python",))
    queue = _queue(app)
    ids = [_queued(app, queue, jobs.finishes) for _ in range(2)]

    rows = [_ended(app, job_id) for job_id in ids]
    _idle(queue)

    assert [(row.status, row.error) for row in rows] == [("failed", "The job's process could not be started")] * 2
    assert len([message for level, message in logged if level == "ERROR" and "could not be started: " in message]) == 2


# --- the app going down ---

def test_shutting_down_ends_a_running_job_at_once_and_its_row_waits_for_the_next_start(app):
    queue = _queue(app)
    job_id = _queued(app, queue, jobs.starts_a_program, 120)
    waiting_id = _queued(app, queue, jobs.finishes)
    program = _pid_in(app.said(job_id, "started program"))

    began = time.monotonic()
    queue.shutdown(wait=True)

    assert time.monotonic() - began < 5
    _until(lambda: _gone(program), 10, "the job's program ending")
    assert (app.row(job_id).status, app.row(waiting_id).status) == ("running", "pending")

    stale, still_waiting = close_out_unfinished_jobs(app.db)  # the app's next start
    assert [(job.id, job.error) for job in stale] == [(job_id, "Job interrupted by application restart")] and still_waiting == 1


def test_a_job_handed_to_the_pool_as_the_app_goes_down_is_never_started(app):
    job_id = app.waiting(jobs.finishes)
    process = JobProcess(job_id, lambda: None)

    process.leave()

    assert process.run() is None and app.row(job_id).status == "pending"


def test_a_runner_started_the_way_the_app_starts_it_takes_its_programs_along_when_the_app_is_gone(app):
    """The app itself is killed: nothing is told, the runner's input just closes."""
    job_id = app.waiting(jobs.starts_a_program, 120)
    runner = subprocess.Popen([*TEST_RUNNER, str(job_id), "--piped"], cwd=BACKEND, stdin=subprocess.PIPE, stdout=subprocess.PIPE,  # nosec B603
                              stderr=subprocess.DEVNULL, start_new_session=True)
    app.started.append(runner)
    runner.stderr = runner.stdout  # nothing of its own to close
    program = _pid_in(app.said(job_id, "started program"))

    runner.stdin.close()

    assert runner.wait(10) in (-signal.SIGTERM, 4)
    _until(lambda: _gone(program), 10, "the job's program ending")
    assert app.row(job_id).status == "running"


# --- the runner the app starts ---

def test_the_app_starts_the_runner_itself_with_the_python_it_runs_on_in_the_backend_folder():
    assert process_module.RUNNER == (sys.executable, "-m", "core.job_runner")
    assert (process_module.BACKEND / "core" / "job_runner.py").is_file()


def test_the_real_runner_started_by_the_queue_runs_nothing_it_does_not_know(app, logged, monkeypatch):
    """The runner the app really starts, on a row that names a stand-in job it has never heard of."""
    monkeypatch.setattr(process_module, "RUNNER", (sys.executable, "-m", "core.job_runner"))
    queue = _queue(app)
    job_id = _queued(app, queue, jobs.finishes)

    row = _ended(app, job_id)

    assert row.status == "failed" and "not a function the jobs table lists" in row.error


def test_two_threads_stopping_and_the_process_ending_do_not_trip_over_each_other(app):
    queue = _queue(app)
    job_id = _queued(app, queue, jobs.waits_for_a_stop, None, 60)
    app.said(job_id, "waiting in process")

    askers = [threading.Thread(target=lambda: [queue.stop(job_id) for _ in range(200)]) for _ in range(4)]
    for asker in askers:
        asker.start()
    for asker in askers:
        asker.join(20)

    assert _ended(app, job_id).status == "cancelled"
    _idle(queue)
    queue.stop(job_id)  # after its end: nothing to tell, nothing raised
