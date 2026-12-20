"""The jobs table is the queue. A waiting job's row says what it runs and with what, the queue starts
the oldest waiting rows as slots come free, and a job still waiting when the app goes down starts
when it is next up. Here a job's own process is stood in for by the pool's thread; the real one is
in test_job_process.py."""

import ast
import json
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest
from loguru import logger
from sqlalchemy import create_engine
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker

import core.job_queue as queue_module
from core.job_cancel import JobCancelled
from core.job_pipe import EXIT_NOT_WAITING
from core.job_queue import JobQueueManager, close_out_unfinished_jobs, job_arguments, place_of, run_job, runner_at, saved_args
from core.job_table import JOBS, RUNNERS
from database import Base
from models.job import Job, update_job_state

BACKEND = Path(__file__).resolve().parent.parent

# What the stand-in jobs below did, in order
RAN = []
# What a stand-in job does while it runs, set by a test
DURING = {}


def _job_that_records(job_id, *args, **kwargs):
    RAN.append((job_id, args, kwargs))
    if "then" in DURING:
        DURING["then"](job_id)


def _job_that_finishes(job_id):
    RAN.append(job_id)
    db = queue_module.SessionLocal()
    update_job_state(db, db.query(Job).filter(Job.id == job_id).first(), status="completed", progress=100, message="Done", completed_at=datetime.now(timezone.utc))
    db.close()


def _job_that_crashes(job_id):
    RAN.append(job_id)
    raise RuntimeError("rclone exploded")


def _job_that_is_stopped(job_id):
    RAN.append(job_id)
    raise JobCancelled(f"Job {job_id} cancelled by user")


def _job_that_finishes_then_is_stopped(job_id):
    _job_that_finishes(job_id)
    raise JobCancelled("late cancel after completion")


STAND_INS = (_job_that_records, _job_that_finishes, _job_that_crashes, _job_that_is_stopped, _job_that_finishes_then_is_stopped)


class _Stepped:
    """A pool that holds what it is handed until the test runs it, on the test's own thread."""

    def __init__(self):
        self.calls = []

    def submit(self, fn, *args):
        self.calls.append((fn, args))

    def shutdown(self, **_kwargs):
        self.calls.clear()

    def run(self):
        """Everything handed over so far, and whatever is handed over while that runs. Returns how many ran."""
        ran = 0
        while self.calls:
            fn, args = self.calls.pop(0)
            try:
                fn(*args)
            except BaseException:  # a pool keeps what a job raises to itself
                pass
            ran += 1
        return ran


class _OnThisThread:
    """Stands in for a job's own process: the job runs on the pool's thread, in the test's own
    process, and ends with what its process would. A test can say how a job's process ends instead."""

    made = []
    ends = {}  # job id → what its process does instead of running the job; returns what it ended with

    def __init__(self, job_id, on_queued):
        self.job_id, self.stop_asked, self.said = job_id, False, []
        self.stops, self.left = [], False
        _OnThisThread.made.append(self)

    def run(self):
        if self.left:
            return None
        if self.job_id in self.ends:
            return self.ends[self.job_id](self)
        try:
            return 0 if run_job(self.job_id) else EXIT_NOT_WAITING
        except JobCancelled:
            return 0
        except Exception:
            return 1

    def stop(self, job_id):
        self.stop_asked = self.stop_asked or job_id == self.job_id
        self.stops.append(job_id)

    def leave(self):
        self.left = True


@pytest.fixture(autouse=True)
def _stand_in_jobs(monkeypatch):
    RAN.clear()
    DURING.clear()
    _OnThisThread.made.clear()
    _OnThisThread.ends.clear()
    monkeypatch.setattr(queue_module, "RUNNERS", RUNNERS | {f"{fn.__module__}:{fn.__name__}" for fn in STAND_INS})
    yield
    RAN.clear()
    DURING.clear()
    _OnThisThread.made.clear()
    _OnThisThread.ends.clear()


def _queue(test_db, monkeypatch, slots=1):
    """A queue on the test's database whose pool the test steps through."""
    monkeypatch.setattr(queue_module, "SessionLocal", lambda: test_db)
    # the queue closes its sessions; keep the test's alive
    monkeypatch.setattr(test_db, "close", lambda: None, raising=False)
    pool = _Stepped()
    monkeypatch.setattr(JobQueueManager, "_create_executor", lambda self: pool)
    return JobQueueManager(max_concurrent=slots, process=_OnThisThread), pool


def _process_of(job):
    return next(process for process in _OnThisThread.made if process.job_id == job.id)


def _waiting_job(test_db, job_type="sync_all", **fields):
    job = Job(job_type=job_type, status="pending", progress=0, message="Queued", **fields)
    test_db.add(job)
    test_db.commit()
    test_db.refresh(job)
    return job


def _state(test_db, job):
    test_db.expire_all()
    return test_db.query(Job).filter(Job.id == job.id).first()


# --- what a waiting job's row keeps ---

def test_a_queued_job_keeps_what_it_runs_and_with_what_on_its_row(test_db, monkeypatch):
    queue, pool = _queue(test_db, monkeypatch)
    job = _waiting_job(test_db)
    payload = {"title": "Amélie", "ids": [1, 2.5, None, True], "nested": {"a": {"b": []}}}

    queue.submit(_job_that_records, job.id, job.id, payload, "full", retries=3, db=test_db)

    saved = _state(test_db, job)
    assert (saved.status, saved.runner) == ("pending", "test_job_queue_table:_job_that_records")
    assert json.loads(saved.args) == {"args": [job.id, payload, "full"], "kwargs": {"retries": 3}}
    assert RAN == []

    assert pool.run() == 1
    assert RAN == [(job.id, (payload, "full"), {"retries": 3})]


def test_the_job_gets_the_values_from_its_row_not_the_callers_own_objects(test_db, monkeypatch):
    queue, pool = _queue(test_db, monkeypatch)
    job = _waiting_job(test_db)
    payload = {"episodes": [[2, 5]]}

    queue.submit(_job_that_records, job.id, job.id, payload, db=test_db)
    payload["episodes"].append([2, 6])  # the caller goes on to change its own copy
    pool.run()

    assert RAN == [(job.id, ({"episodes": [[2, 5]]},), {})]


def test_a_function_the_jobs_table_does_not_list_is_refused_and_its_job_fails(test_db, monkeypatch):
    queue, pool = _queue(test_db, monkeypatch)
    job = _waiting_job(test_db)

    def unlisted(job_id):
        RAN.append(job_id)

    with pytest.raises(ValueError, match="not a function the jobs table lists"):
        queue.submit(unlisted, job.id, job.id, db=test_db)
    with pytest.raises(ValueError, match="not a function the jobs table lists"):
        queue.submit(lambda: None, job.id, db=test_db)

    saved = _state(test_db, job)
    assert (saved.status, saved.runner, saved.args) == ("failed", None, None)
    assert "not a function the jobs table lists" in saved.error
    assert pool.run() == 0 and RAN == []


@pytest.mark.parametrize("value", [
    (1, 2),                             # would come back a list
    {"pair": (1, 2)},
    {1: "one"},                         # would come back keyed by text
    {"when": datetime(2026, 12, 19)},
    {"path": Path("/tmp/x")},
    {"ids": {1, 2}},
    b"raw",
    object(),
], ids=["tuple", "nested tuple", "number key", "datetime", "path", "set", "bytes", "object"])
def test_arguments_that_would_not_come_back_as_they_went_in_are_refused(test_db, monkeypatch, value):
    queue, pool = _queue(test_db, monkeypatch)
    job = _waiting_job(test_db)

    with pytest.raises(TypeError, match="plain data"):
        queue.submit(_job_that_records, job.id, job.id, value, db=test_db)

    saved = _state(test_db, job)
    assert saved.status == "failed" and "plain data" in saved.error
    assert pool.run() == 0 and RAN == []


def test_saved_arguments_read_back_equal_to_what_was_given():
    given = ((7, {"a": [1, {"b": None}], "c": "é"}, True, 1.5, "x"), {"mode": "full", "n": 0})
    assert json.loads(saved_args(*given)) == {"args": list(given[0]), "kwargs": given[1]}


def test_a_job_whose_record_is_no_longer_waiting_is_not_queued(test_db, monkeypatch):
    queue, pool = _queue(test_db, monkeypatch)
    job = _waiting_job(test_db)
    test_db.query(Job).filter(Job.id == job.id).update({"status": "cancelled"})
    test_db.commit()

    queue.submit(_job_that_records, job.id, job.id, db=test_db)
    queue.submit(_job_that_records, 987654, 987654, db=test_db)  # no such record

    assert _state(test_db, job).runner is None
    assert pool.run() == 0 and RAN == []


def test_what_a_job_was_queued_with_can_be_read_by_name(test_db, monkeypatch):
    from modules.tools import run_tool_background_job

    queue, _pool = _queue(test_db, monkeypatch)
    job = _waiting_job(test_db, job_type="tools")
    queue.submit(run_tool_background_job, job.id, job.id, "plex_cleanup", True, {"kinds": ["poster"]}, db=test_db)

    named = job_arguments(_state(test_db, job))
    assert named == {"job_id": job.id, "tool_id": "plex_cleanup", "dry_run": True, "settings": {"kinds": ["poster"]}}
    assert job_arguments(_waiting_job(test_db)) == {}


# --- the order jobs start in ---

def test_jobs_start_oldest_first_one_at_a_time(test_db, monkeypatch):
    queue, pool = _queue(test_db, monkeypatch)
    jobs = [_waiting_job(test_db) for _ in range(4)]
    # queued out of order: the table's order decides, not the order of the calls
    for job in (jobs[2], jobs[0], jobs[3], jobs[1]):
        queue.submit(_job_that_finishes, job.id, job.id, db=test_db)
        assert len(pool.calls) == 1  # one slot: one job handed to the pool at a time

    assert [status for status in (_state(test_db, job).status for job in jobs)] == ["pending"] * 4
    pool.run()

    # the first call was handed over before the older jobs were queued; from there on, oldest first
    assert RAN == [jobs[2].id, jobs[0].id, jobs[1].id, jobs[3].id]
    assert all(_state(test_db, job).status == "completed" for job in jobs)


def test_a_job_queued_while_another_runs_waits_for_it(test_db, monkeypatch):
    queue, pool = _queue(test_db, monkeypatch)
    first, second = _waiting_job(test_db), _waiting_job(test_db)
    seen = []

    def queue_the_second(job_id):
        if job_id == first.id:
            queue.submit(_job_that_records, second.id, second.id, "second", db=test_db)
            seen.append((_state(test_db, first).status, _state(test_db, second).status, len(pool.calls)))

    DURING["then"] = queue_the_second
    queue.submit(_job_that_records, first.id, first.id, "first", db=test_db)
    pool.run()

    assert seen == [("running", "pending", 0)]  # the second was not handed to the pool while the first ran
    assert [(job_id, args) for job_id, args, _kwargs in RAN] == [(first.id, ("first",)), (second.id, ("second",))]


def test_a_job_can_queue_the_job_that_follows_it(test_db, monkeypatch):
    queue, pool = _queue(test_db, monkeypatch)
    first = _waiting_job(test_db)
    follow = {}

    def queue_a_follow_up(job_id):
        if job_id == first.id:
            follow["job"] = _waiting_job(test_db)
            queue.submit(_job_that_records, follow["job"].id, follow["job"].id, "follow-up", db=test_db)

    DURING["then"] = queue_a_follow_up
    queue.submit(_job_that_records, first.id, first.id, db=test_db)
    assert pool.run() == 2

    assert [job_id for job_id, _args, _kwargs in RAN] == [first.id, follow["job"].id]


def test_as_many_jobs_start_at_once_as_there_are_slots(test_db, monkeypatch):
    queue, pool = _queue(test_db, monkeypatch, slots=2)
    jobs = [_waiting_job(test_db) for _ in range(3)]
    for job in jobs:
        queue.submit(_job_that_finishes, job.id, job.id, db=test_db)

    assert [args[0] for _fn, args in pool.calls] == [jobs[0].id, jobs[1].id]
    pool.run()
    assert RAN == [job.id for job in jobs]


def test_a_waiting_row_with_nothing_to_start_it_is_left_alone(test_db, monkeypatch):
    """A workflow's step has a waiting row of its own that the workflow runs itself."""
    queue, pool = _queue(test_db, monkeypatch)
    step = _waiting_job(test_db)
    job = _waiting_job(test_db)

    queue.submit(_job_that_finishes, job.id, job.id, db=test_db)
    pool.run()

    assert RAN == [job.id]
    assert _state(test_db, step).status == "pending"


# --- Stop ---

def test_a_job_stopped_while_it_waits_never_starts(test_db, monkeypatch):
    queue, pool = _queue(test_db, monkeypatch)
    first, second = _waiting_job(test_db), _waiting_job(test_db)
    queue.submit(_job_that_finishes, first.id, first.id, db=test_db)
    queue.submit(_job_that_finishes, second.id, second.id, db=test_db)

    assert queue.cancel(test_db, second.id) is True
    assert queue.cancel(test_db, second.id) is False  # it is no longer waiting
    pool.run()

    assert RAN == [first.id]
    assert _state(test_db, second).status == "cancelled"


def test_a_stop_that_lands_as_the_queue_picks_the_job_up_still_keeps_it_from_starting(test_db, monkeypatch):
    """The queue has handed the job to its pool, the job has not taken its row yet, and Stop comes in."""
    queue, pool = _queue(test_db, monkeypatch)
    job = _waiting_job(test_db)
    queue.submit(_job_that_finishes, job.id, job.id, db=test_db)
    assert len(pool.calls) == 1

    assert queue.cancel(test_db, job.id) is True
    pool.run()

    assert RAN == []
    assert _state(test_db, job).status == "cancelled"


def test_a_job_that_has_started_is_not_stopped_by_the_queue(test_db, monkeypatch):
    queue, pool = _queue(test_db, monkeypatch)
    job = _waiting_job(test_db)
    seen = []
    DURING["then"] = lambda job_id: seen.append((queue.cancel(test_db, job_id), _state(test_db, job).status))

    queue.submit(_job_that_records, job.id, job.id, db=test_db)
    pool.run()

    assert seen == [(False, "running")]


def test_the_stop_route_stops_a_waiting_job_for_good(client, test_db, monkeypatch):
    queue, pool = _queue(test_db, monkeypatch)
    monkeypatch.setattr("api.jobs.job_queue", queue)
    job = _waiting_job(test_db)
    queue.submit(_job_that_finishes, job.id, job.id, db=test_db)

    response = client.post(f"/api/jobs/{job.id}/cancel")
    assert response.status_code == 200
    assert (response.json()["status"], response.json()["message"]) == ("cancelled", "Stopped by user")
    pool.run()

    saved = _state(test_db, job)
    assert RAN == [] and saved.status == "cancelled" and saved.completed_at is not None
    assert (saved.runner, saved.args) == (None, None)
    assert _process_of(job).stops == []  # it never started: there is nothing to tell its process


def test_the_stop_route_tells_the_process_of_a_job_that_has_started(client, test_db, monkeypatch):
    queue, pool = _queue(test_db, monkeypatch)
    monkeypatch.setattr("api.jobs.job_queue", queue)
    job = _waiting_job(test_db)
    seen = []

    def stop_from_the_page(job_id):
        response = client.post(f"/api/jobs/{job_id}/cancel")
        seen.append((response.status_code, response.json()["status"], response.json()["message"]))

    DURING["then"] = stop_from_the_page
    queue.submit(_job_that_records, job.id, job.id, db=test_db)
    pool.run()

    assert seen == [(200, "running", "Stopping…")]
    assert (_process_of(job).stops, _process_of(job).stop_asked) == ([job.id], True)


def test_a_stop_is_passed_to_every_jobs_process_and_only_the_jobs_own_is_asked_to_end(test_db, monkeypatch):
    """A workflow's step has a row of its own and runs in the workflow's process: which one, the queue cannot tell."""
    queue, pool = _queue(test_db, monkeypatch, slots=2)
    workflow, other = _waiting_job(test_db, job_type="workflow"), _waiting_job(test_db)
    step = Job(job_type="sync_all", status="running", progress=0, message="Step 1/5")
    test_db.add(step)
    test_db.commit()
    for job in (workflow, other):
        queue.submit(_job_that_finishes, job.id, job.id, db=test_db)

    queue.stop(step.id)
    queue.stop(other.id)

    assert (_process_of(workflow).stops, _process_of(workflow).stop_asked) == ([step.id, other.id], False)
    assert (_process_of(other).stops, _process_of(other).stop_asked) == ([step.id, other.id], True)


# --- a job whose process ends before the job does ---

def _ends_with(code, *, after=None, said=()):
    """A process that takes its job's row, as the runner does, and then ends with `code`."""
    def end(process):
        queue_module._claim(process.job_id)
        if after is not None:
            after(process)
        process.said = list(said)
        return code
    return end


@pytest.mark.parametrize("code, why", [
    (-9, "The job's process was ended before the job finished (signal 9)"),
    (7, "The job's process ended before the job finished (exit code 7)"),
    (0, "The job ended without saying how it went"),
], ids=["killed", "died", "returned"])
def test_a_job_left_running_by_a_process_that_has_ended_is_failed_and_the_next_job_runs(test_db, monkeypatch, code, why):
    queue, pool = _queue(test_db, monkeypatch)
    job, next_job = _waiting_job(test_db), _waiting_job(test_db)
    _OnThisThread.ends[job.id] = _ends_with(code)
    queue.submit(_job_that_finishes, job.id, job.id, db=test_db)
    queue.submit(_job_that_finishes, next_job.id, next_job.id, db=test_db)
    pool.run()

    saved = _state(test_db, job)
    assert (saved.status, saved.error, saved.progress) == ("failed", why, 100)
    assert saved.completed_at is not None and (saved.runner, saved.args) == (None, None)
    assert RAN == [next_job.id] and _state(test_db, next_job).status == "completed"


def test_a_process_that_ends_before_it_takes_its_job_does_not_have_it_started_again(test_db, monkeypatch):
    queue, pool = _queue(test_db, monkeypatch)
    job = _waiting_job(test_db)
    _OnThisThread.ends[job.id] = lambda process: 1  # it never got as far as its row
    queue.submit(_job_that_finishes, job.id, job.id, db=test_db)

    assert pool.run() == 1  # once, not again and again

    saved = _state(test_db, job)
    assert (saved.status, saved.error) == ("failed", "The job's process ended before the job finished (exit code 1)")
    assert RAN == [] and len(_OnThisThread.made) == 1


def test_a_process_that_cannot_be_started_fails_its_job_and_the_next_job_runs(test_db, monkeypatch):
    queue, pool = _queue(test_db, monkeypatch)
    job, next_job = _waiting_job(test_db), _waiting_job(test_db)

    def no_memory(process):
        raise OSError("Cannot allocate memory")

    _OnThisThread.ends[job.id] = no_memory
    queue.submit(_job_that_finishes, job.id, job.id, db=test_db)
    queue.submit(_job_that_finishes, next_job.id, next_job.id, db=test_db)
    pool.run()

    assert (_state(test_db, job).status, _state(test_db, job).error) == ("failed", "The job's process could not be started")
    assert RAN == [next_job.id]


def test_a_job_whose_process_was_ended_after_a_stop_ends_as_stopped(test_db, monkeypatch):
    queue, pool = _queue(test_db, monkeypatch)
    job = _waiting_job(test_db)
    _OnThisThread.ends[job.id] = _ends_with(-15, after=lambda process: queue.stop(process.job_id))
    queue.submit(_job_that_finishes, job.id, job.id, db=test_db)
    pool.run()

    saved = _state(test_db, job)
    assert (saved.status, saved.message, saved.error) == ("cancelled", "Stopped by user", None)
    assert saved.completed_at is not None and (saved.runner, saved.args) == (None, None)


def test_the_steps_a_workflow_left_running_are_closed_out_with_it(test_db, monkeypatch):
    queue, pool = _queue(test_db, monkeypatch)
    workflow = _waiting_job(test_db, job_type="workflow")
    step = Job(job_type="sync_all", status="pending", progress=0, message="Workflow requested sync all")
    done = Job(job_type="idarr", status="completed", progress=100, message="Done")
    asked = _waiting_job(test_db)  # a row the web app has just made, about to be queued
    test_db.add_all([step, done])
    test_db.commit()

    def step_starts(process):
        update_job_state(test_db, step, status="running", message="Syncing")

    _OnThisThread.ends[workflow.id] = _ends_with(-9, after=step_starts)
    queue.submit(_job_that_finishes, workflow.id, workflow.id, db=test_db)
    pool.run()

    why = "The job's process was ended before the job finished (signal 9)"
    assert [(_state(test_db, job).status, _state(test_db, job).error) for job in (workflow, step)] == [("failed", why), ("failed", why)]
    assert (_state(test_db, done).status, _state(test_db, asked).status) == ("completed", "pending")


def test_the_steps_of_a_stopped_workflow_end_as_stopped_with_it(test_db, monkeypatch):
    queue, pool = _queue(test_db, monkeypatch)
    workflow = _waiting_job(test_db, job_type="workflow")
    step = Job(job_type="sync_all", status="running", progress=30, message="Syncing")
    test_db.add(step)
    test_db.commit()
    _OnThisThread.ends[workflow.id] = _ends_with(-15, after=lambda process: queue.stop(workflow.id))
    queue.submit(_job_that_finishes, workflow.id, workflow.id, db=test_db)
    pool.run()

    assert [(_state(test_db, job).status, _state(test_db, job).message) for job in (workflow, step)] == [("cancelled", "Stopped by user")] * 2


def test_while_another_jobs_process_runs_only_the_ended_jobs_own_row_is_closed_out(test_db, monkeypatch):
    """With more than one slot a row still running may be a step of the workflow that is still going."""
    queue, pool = _queue(test_db, monkeypatch, slots=2)
    died, workflow = _waiting_job(test_db), _waiting_job(test_db, job_type="workflow")
    step = Job(job_type="sync_all", status="running", progress=30, message="Syncing")
    test_db.add(step)
    test_db.commit()
    seen = []
    _OnThisThread.ends[died.id] = _ends_with(-9)
    _OnThisThread.ends[workflow.id] = _ends_with(0, after=lambda process: (seen.append(_state(test_db, step).status), _job_that_finishes(workflow.id)))
    queue.submit(_job_that_finishes, died.id, died.id, db=test_db)
    queue.submit(_job_that_finishes, workflow.id, workflow.id, db=test_db)
    pool.run()

    assert _state(test_db, died).status == "failed"
    assert seen == ["running"]  # the other job's end left the step alone while its workflow ran
    assert (_state(test_db, workflow).status, _state(test_db, step).status) == ("completed", "failed")  # the workflow ended and left it: now nothing runs


def test_what_an_ended_process_last_said_is_logged_with_its_end(test_db, monkeypatch):
    queue, pool = _queue(test_db, monkeypatch)
    job = _waiting_job(test_db)
    lines = []
    sink = logger.add(lambda message: lines.append(message.record["message"]), level="DEBUG", format="{message}")
    try:
        _OnThisThread.ends[job.id] = _ends_with(1, said=["Traceback (most recent call last):", "ModuleNotFoundError: No module named 'gone'"])
        queue.submit(_job_that_finishes, job.id, job.id, db=test_db)
        pool.run()
    finally:
        logger.remove(sink)

    about = [line.split("] ", 1)[1][2:] for line in lines if f"Job {job.id}" in line or "The job's process" in line]
    assert about == [
        f"Job {job.id} started (1/1 slots active)",
        f"The job's process ended before the job finished (exit code 1); marked failed: job {job.id}",
        f"Job {job.id}'s process said: Traceback (most recent call last):",
        f"Job {job.id}'s process said: ModuleNotFoundError: No module named 'gone'",
        f"Job {job.id} completed (0/1 slots active)",
    ]


def test_a_job_stopped_as_its_process_started_is_said_to_be_skipped(test_db, monkeypatch):
    queue, pool = _queue(test_db, monkeypatch)
    job = _waiting_job(test_db)
    lines = []
    sink = logger.add(lambda message: lines.append(message.record["message"]), level="DEBUG", format="{message}")
    try:
        queue.submit(_job_that_finishes, job.id, job.id, db=test_db)
        queue.cancel(test_db, job.id)
        pool.run()
    finally:
        logger.remove(sink)

    assert any(line.endswith(f"Job {job.id} skipped (cancelled before start)") for line in lines)
    assert _state(test_db, job).status == "cancelled" and RAN == []


# --- rows the database will not take when their job's process has ended ---

def _refusing(monkeypatch, times, before=None):
    """The database refuses a close-out's write `times` times, then takes it. Returns the tries made."""
    real, tries = queue_module.close_out_ended, []

    def close_out(job_id, *args, **kwargs):
        tries.append(job_id)
        if before is not None:
            before()
        if len(tries) <= times:
            raise OperationalError("UPDATE jobs SET status=?", {}, Exception("database is locked"))
        return real(job_id, *args, **kwargs)

    monkeypatch.setattr(queue_module, "close_out_ended", close_out)
    monkeypatch.setattr(queue_module, "CLOSE_OUT_RETRY_SECONDS", 0)
    return tries


def test_rows_the_database_would_not_take_are_closed_out_on_a_later_try(test_db, monkeypatch):
    queue, pool = _queue(test_db, monkeypatch)
    job, next_job = _waiting_job(test_db), _waiting_job(test_db)
    tries = _refusing(monkeypatch, times=2)
    _OnThisThread.ends[job.id] = _ends_with(7)
    lines = []
    sink = logger.add(lambda message: lines.append(message.record["message"]), level="ERROR", format="{message}")
    try:
        queue.submit(_job_that_finishes, job.id, job.id, db=test_db)
        queue.submit(_job_that_finishes, next_job.id, next_job.id, db=test_db)
        pool.run()
    finally:
        logger.remove(sink)

    assert tries == [job.id] * 3
    assert (_state(test_db, job).status, _state(test_db, job).error) == ("failed", "The job's process ended before the job finished (exit code 7)")
    assert RAN == [next_job.id] and queue._unclosed == set()
    refused = [line for line in lines if "Could not close out" in line]
    assert len(refused) == 2 and all("(trying again in 0s): " in line and "database is locked" in line for line in refused)


def test_a_job_whose_row_cannot_be_closed_out_is_not_started_again_until_the_app_is(test_db, monkeypatch):
    queue, pool = _queue(test_db, monkeypatch)
    job, next_job = _waiting_job(test_db), _waiting_job(test_db)
    tries = _refusing(monkeypatch, times=10_000)
    _OnThisThread.ends[job.id] = lambda process: 1  # it could not take its row either, so the row is still waiting
    lines = []
    sink = logger.add(lambda message: lines.append(message.record["message"]), level="ERROR", format="{message}")
    try:
        queue.submit(_job_that_finishes, job.id, job.id, db=test_db)
        queue.submit(_job_that_finishes, next_job.id, next_job.id, db=test_db)
        ran = pool.run()
    finally:
        logger.remove(sink)

    assert ran == 2  # each job's process once: not the first one again and again
    assert tries.count(job.id) == queue_module.CLOSE_OUT_TRIES
    assert (_state(test_db, job).status, _state(test_db, job).runner is not None) == ("pending", True)
    assert [process.job_id for process in _OnThisThread.made] == [job.id, next_job.id] and RAN == [next_job.id]
    assert sum("(left as it is until the app is next started): " in line for line in lines) == 1

    queue.look()
    assert pool.run() == 0  # still not started by a later look

    # the app's next start: the row is still waiting, and now its process takes it
    queue.shutdown()
    _OnThisThread.ends.clear()
    queue.start()
    pool.run()
    assert _state(test_db, job).status == "completed" and RAN == [next_job.id, job.id]


def test_a_queue_that_is_shut_down_stops_trying_to_close_out(test_db, monkeypatch):
    queue, pool = _queue(test_db, monkeypatch)
    job = _waiting_job(test_db)
    tries = _refusing(monkeypatch, times=10_000, before=lambda: queue.shutdown(wait=False))
    _OnThisThread.ends[job.id] = _ends_with(7)
    queue.submit(_job_that_finishes, job.id, job.id, db=test_db)
    pool.run()

    assert tries == [job.id]
    assert _state(test_db, job).status == "running" and queue._unclosed == set()  # left to the app's next start


def test_a_queue_that_is_started_again_closes_out_again(test_db, monkeypatch):
    queue, pool = _queue(test_db, monkeypatch)
    queue.shutdown()
    queue.start()
    job = _waiting_job(test_db)
    _OnThisThread.ends[job.id] = _ends_with(7)
    queue.submit(_job_that_finishes, job.id, job.id, db=test_db)
    pool.run()

    assert _state(test_db, job).status == "failed"


def test_the_rows_to_close_out_are_chosen_under_the_queues_lock_and_written_outside_it(test_db, monkeypatch):
    """A request that queues a job needs the queue's lock, and must not wait for the database with it."""
    queue, pool = _queue(test_db, monkeypatch)
    job = _waiting_job(test_db)
    held = {}
    choose, write = queue_module.left_unfinished, queue_module.close_out_ended
    monkeypatch.setattr(queue_module, "left_unfinished", lambda *args, **kwargs: (held.update(choosing=queue.lock.locked()), choose(*args, **kwargs))[1])
    monkeypatch.setattr(queue_module, "close_out_ended", lambda *args, **kwargs: (held.update(writing=queue.lock.locked()), write(*args, **kwargs))[1])
    _OnThisThread.ends[job.id] = _ends_with(7)
    queue.submit(_job_that_finishes, job.id, job.id, db=test_db)
    pool.run()

    assert held == {"choosing": True, "writing": False}
    assert _state(test_db, job).status == "failed"


def test_only_the_rows_chosen_are_closed_out_and_only_if_still_unfinished(test_db, monkeypatch):
    queue, pool = _queue(test_db, monkeypatch)
    workflow = _waiting_job(test_db, job_type="workflow")
    step, finished_step = (Job(job_type=kind, status="running", progress=30, message="Going") for kind in ("sync_all", "idarr"))
    started_since = _waiting_job(test_db)
    test_db.add_all([step, finished_step])
    test_db.commit()

    def meanwhile():
        # between the rows being chosen and written: one of them ends by itself, and another job starts
        update_job_state(test_db, finished_step, status="completed", progress=100, message="Done")
        update_job_state(test_db, started_since, status="running")

    _refusing(monkeypatch, times=0, before=meanwhile)
    _OnThisThread.ends[workflow.id] = _ends_with(-9)
    queue.submit(_job_that_finishes, workflow.id, workflow.id, db=test_db)
    pool.run()

    assert [_state(test_db, job).status for job in (workflow, step)] == ["failed", "failed"]
    assert (_state(test_db, finished_step).status, _state(test_db, finished_step).message) == ("completed", "Done")
    assert _state(test_db, started_since).status == "running"


# --- a job that ends without closing out its own row ---

def test_cancelled_runner_without_a_wrapper_ends_as_cancelled(test_db, monkeypatch):
    queue, pool = _queue(test_db, monkeypatch)
    job = _waiting_job(test_db)
    queue.submit(_job_that_is_stopped, job.id, job.id, db=test_db)
    pool.run()

    saved = _state(test_db, job)
    assert (saved.status, saved.message) == ("cancelled", "Stopped by user")
    assert saved.completed_at is not None


def test_crashing_runner_without_a_wrapper_ends_as_failed(test_db, monkeypatch):
    queue, pool = _queue(test_db, monkeypatch)
    job, next_job = _waiting_job(test_db), _waiting_job(test_db)
    queue.submit(_job_that_crashes, job.id, job.id, db=test_db)
    queue.submit(_job_that_finishes, next_job.id, next_job.id, db=test_db)
    pool.run()

    saved = _state(test_db, job)
    assert (saved.status, saved.error) == ("failed", "rclone exploded")
    assert saved.completed_at is not None
    assert RAN == [job.id, next_job.id]  # the queue goes on to the next job


def test_runner_that_finalized_itself_is_left_alone(test_db, monkeypatch):
    queue, pool = _queue(test_db, monkeypatch)
    job = _waiting_job(test_db)
    queue.submit(_job_that_finishes_then_is_stopped, job.id, job.id, db=test_db)
    pool.run()

    saved = _state(test_db, job)
    assert (saved.status, saved.message) == ("completed", "Done")


@pytest.mark.parametrize("runner, ended", [(_job_that_finishes, "completed"), (_job_that_crashes, "failed"), (_job_that_is_stopped, "cancelled")])
def test_a_job_that_has_ended_no_longer_keeps_its_arguments(test_db, monkeypatch, runner, ended):
    queue, pool = _queue(test_db, monkeypatch)
    job = _waiting_job(test_db)
    queue.submit(runner, job.id, job.id, db=test_db)
    assert _state(test_db, job).args is not None
    pool.run()

    saved = _state(test_db, job)
    assert (saved.status, saved.runner, saved.args) == (ended, None, None)


@pytest.mark.parametrize("runner, args, reason", [
    ("modules.gone:run_gone_job", '{"args": [], "kwargs": {}}', "not a function the jobs table lists"),
    ("test_job_queue_table:_job_that_records", "{not json", "Expecting property name"),
], ids=["a function that is gone", "arguments that cannot be read"])
def test_a_row_the_queue_cannot_start_fails_and_the_next_job_still_runs(test_db, monkeypatch, runner, args, reason):
    queue, pool = _queue(test_db, monkeypatch)
    broken = _waiting_job(test_db, runner=runner, args=args)
    job = _waiting_job(test_db)
    queue.submit(_job_that_finishes, job.id, job.id, db=test_db)
    pool.run()

    saved = _state(test_db, broken)
    assert saved.status == "failed" and reason in saved.error
    assert RAN == [job.id]


def test_looking_for_waiting_jobs_never_raises(test_db, monkeypatch):
    queue, pool = _queue(test_db, monkeypatch)

    def no_database():
        raise RuntimeError("database is locked")

    monkeypatch.setattr(queue_module, "SessionLocal", no_database)
    queue.look()
    assert pool.calls == []


# --- the app going down and coming back up ---

def test_what_the_last_run_left_unfinished_is_closed_out_but_a_waiting_job_keeps_its_place(test_db, monkeypatch):
    queue, pool = _queue(test_db, monkeypatch)
    waiting = [_waiting_job(test_db), _waiting_job(test_db, job_type="idarr")]
    for job in waiting:
        queue.submit(_job_that_finishes, job.id, job.id, db=test_db)
    pool.calls.clear()  # the app went down before either started
    running = Job(job_type="workflow", status="running", progress=40, message="Step 2/5", runner="modules.flow:run_flow_background_job", args='{"args": [1], "kwargs": {}}')
    running_idarr = Job(job_type="idarr", status="running", progress=5, message="Looking up")
    step = Job(job_type="sync_all", status="pending", progress=0, message="Starting")  # a workflow's step: nothing to start it with
    done = Job(job_type="sync_all", status="completed", progress=100, message="Done")
    test_db.add_all([running, running_idarr, step, done])
    test_db.commit()

    stale, still_waiting = close_out_unfinished_jobs(test_db)

    assert {job.id for job in stale} == {running.id, running_idarr.id, step.id} and still_waiting == 2
    assert (_state(test_db, running).status, _state(test_db, running).error) == ("failed", "Job interrupted by application restart")
    assert (running.runner, running.args, running.completed_at is not None) == (None, None, True)
    assert _state(test_db, running_idarr).error == "Stale IDarr job after application shutdown; job was not resumed"
    assert (_state(test_db, step).status, _state(test_db, done).status) == ("failed", "completed")
    assert [_state(test_db, job).status for job in waiting] == ["pending", "pending"]

    # the app is up again: a new queue starts what was left waiting, oldest first
    restarted, pool = _queue(test_db, monkeypatch)
    restarted.start()
    pool.run()
    assert RAN == [job.id for job in waiting]
    assert [_state(test_db, job).status for job in waiting] == ["completed", "completed"]


def test_shutting_down_ends_the_jobs_that_run_and_leaves_their_rows_for_the_next_start(test_db, monkeypatch):
    queue, pool = _queue(test_db, monkeypatch, slots=2)
    running, handed_over, waiting = _waiting_job(test_db), _waiting_job(test_db), _waiting_job(test_db)
    step = Job(job_type="sync_all", status="running", progress=30, message="Syncing")
    test_db.add(step)
    test_db.commit()
    seen = []

    def app_goes_down(process):
        queue.shutdown(wait=False, cancel_futures=True)
        seen.append([made.left for made in _OnThisThread.made])

    _OnThisThread.ends[running.id] = _ends_with(-15, after=app_goes_down)
    for job in (running, handed_over, waiting):
        queue.submit(_job_that_finishes, job.id, job.id, db=test_db)
    pool.run()

    assert seen == [[True, True]]  # the one that runs and the one handed to the pool, which then never starts
    assert [_state(test_db, job).status for job in (running, handed_over, waiting, step)] == ["running", "pending", "pending", "running"]
    assert RAN == []

    stale, still_waiting = close_out_unfinished_jobs(test_db)  # the app's next start
    assert {job.id for job in stale} == {running.id, step.id} and still_waiting == 2


def test_a_queue_that_is_shut_down_starts_nothing_and_leaves_the_waiting_jobs_waiting(test_db, monkeypatch):
    queue, pool = _queue(test_db, monkeypatch)
    jobs = [_waiting_job(test_db) for _ in range(2)]
    for job in jobs:
        queue.submit(_job_that_finishes, job.id, job.id, db=test_db)

    queue.shutdown(wait=False, cancel_futures=True)
    queue.look()
    assert pool.run() == 0 and RAN == []
    assert [_state(test_db, job).status for job in jobs] == ["pending", "pending"]
    assert all(_state(test_db, job).runner for job in jobs)

    queue.start()
    pool.run()
    assert RAN == [job.id for job in jobs]


# --- on real threads, each with its own connection ---

def _threaded_job(job_id, seconds):
    with _LIVE["lock"]:
        _LIVE["now"] += 1
        _LIVE["most"] = max(_LIVE["most"], _LIVE["now"])
        _LIVE["order"].append(job_id)
    _LIVE["go"].wait(10)
    time.sleep(seconds)
    db = queue_module.SessionLocal()
    try:
        update_job_state(db, db.query(Job).filter(Job.id == job_id).first(), status="completed", progress=100, completed_at=datetime.now(timezone.utc))
    finally:
        db.close()
        with _LIVE["lock"]:
            _LIVE["now"] -= 1


_LIVE = {"lock": threading.Lock(), "now": 0, "most": 0, "order": []}


@pytest.mark.parametrize("slots", [1, 3])
def test_on_real_threads_every_job_runs_once_and_never_more_at_once_than_there_are_slots(tmp_path, monkeypatch, slots):
    engine = create_engine(f"sqlite:///{tmp_path / 'queue.db'}", connect_args={"check_same_thread": False, "timeout": 30})
    Base.metadata.create_all(bind=engine, tables=[Job.__table__])
    Session = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    monkeypatch.setattr(queue_module, "SessionLocal", Session)
    monkeypatch.setattr(queue_module, "RUNNERS", queue_module.RUNNERS | {f"{_threaded_job.__module__}:_threaded_job"})
    _LIVE.update(now=0, most=0, order=[], go=threading.Event())
    queue = JobQueueManager(max_concurrent=slots, process=_OnThisThread)
    db = Session()
    try:
        ids = []
        for _ in range(12):
            job = Job(job_type="sync_all", status="pending", progress=0, message="Queued")
            db.add(job)
            db.commit()
            ids.append(job.id)
        stopped = ids[-2]
        for job_id in ids:
            queue.submit(_threaded_job, job_id, job_id, 0.02, db=db)
        # The first jobs hold every slot until told to go on, so the rest are still waiting
        deadline = time.monotonic() + 10
        while _LIVE["now"] < slots and time.monotonic() < deadline:
            time.sleep(0.01)
        assert _LIVE["now"] == slots
        assert queue.cancel(db, stopped) is True
        _LIVE["go"].set()

        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            db.expire_all()
            if db.query(Job).filter(Job.status.in_(("pending", "running"))).count() == 0:
                break
            time.sleep(0.02)
        queue.shutdown(wait=True)

        ran = [job_id for job_id in ids if job_id != stopped]
        assert sorted(_LIVE["order"]) == ran  # each once, the stopped one never
        assert _LIVE["most"] == slots
        if slots == 1:
            assert _LIVE["order"] == ran  # oldest first
        db.expire_all()
        assert {job.id: job.status for job in db.query(Job)} == {**{job_id: "completed" for job_id in ran}, stopped: "cancelled"}
        assert db.query(Job).filter(Job.args.isnot(None)).count() == 0
    finally:
        db.close()
        engine.dispose()


def _job_that_waits(job_id):
    _LIVE["order"].append(job_id)
    _LIVE["started"].set()
    _LIVE["release"].wait(10)


def test_shutting_down_waits_for_a_job_that_is_ending_instead_of_locking_it_out(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'queue.db'}", connect_args={"check_same_thread": False, "timeout": 30})
    Base.metadata.create_all(bind=engine, tables=[Job.__table__])
    Session = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    monkeypatch.setattr(queue_module, "SessionLocal", Session)
    monkeypatch.setattr(queue_module, "RUNNERS", queue_module.RUNNERS | {f"{_job_that_waits.__module__}:_job_that_waits"})
    _LIVE.update(order=[], started=threading.Event(), release=threading.Event())
    queue = JobQueueManager(max_concurrent=1, process=_OnThisThread)
    db = Session()
    try:
        running, waiting = Job(job_type="sync_all", status="pending"), Job(job_type="sync_all", status="pending")
        db.add_all([running, waiting])
        db.commit()
        for job in (running, waiting):
            queue.submit(_job_that_waits, job.id, job.id, db=db)
        assert _LIVE["started"].wait(10)

        closing = threading.Thread(target=lambda: queue.shutdown(wait=True))
        closing.start()
        time.sleep(0.1)  # the shutdown is waiting on the job by now
        _LIVE["release"].set()
        closing.join(10)

        assert not closing.is_alive()
        assert _LIVE["order"] == [running.id]  # the waiting job was not started on the way down
        db.expire_all()
        assert db.query(Job.status).filter(Job.id == waiting.id).scalar() == "pending"
    finally:
        _LIVE["release"].set()
        db.close()
        engine.dispose()


# --- the jobs table and the places that queue a job ---

def test_every_function_the_jobs_table_lists_is_there_to_be_run():
    assert RUNNERS == {place for job in JOBS for place in job.runs}
    for place in sorted(RUNNERS):
        function = runner_at(place)
        assert callable(function) and place_of(function) == place


def _imports(tree, module):
    """What each name in a file stands for, as "module:name": its imports (also those inside functions) and its own functions."""
    names = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            for alias in node.names:
                names[alias.asname or alias.name] = f"{node.module}:{alias.name}"
    for node in tree.body:
        if isinstance(node, ast.FunctionDef):
            names[node.name] = f"{module}:{node.name}"
    return names


def _queue_calls():
    """Every call that hands a job to the queue in the app's code: (file, line, the function named, has db=)."""
    calls = []
    for path in sorted(BACKEND.rglob("*.py")):
        relative = path.relative_to(BACKEND)
        if relative.parts[0] in {"tests", "alembic", ".venv", "venv"}:
            continue
        tree = ast.parse(path.read_text(), filename=str(path))
        names = _imports(tree, ".".join(relative.with_suffix("").parts))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            called = ast.unparse(node.func)
            if called == "job_queue.submit":
                named, has_db = node.args[0], any(keyword.arg == "db" for keyword in node.keywords)
            elif called == "_queue_pending_job":
                named, has_db = node.args[2], True  # (db, job type, function, …): it passes its own session on
            else:
                continue
            calls.append((str(relative), node.lineno, names.get(named.id) if isinstance(named, ast.Name) else None, has_db, ast.unparse(named)))
    return calls


def test_every_place_that_queues_a_job_names_a_function_the_jobs_table_lists():
    calls = _queue_calls()
    assert len(calls) >= 30
    # the scheduler's helper queues whichever function its own callers name, and those are checked above
    passed_on = [call for call in calls if call[0] == "core/scheduler.py" and call[4] == "runner"]
    assert len(passed_on) == 1
    unlisted = [f"{file}:{line} {written}" for file, line, place, _has_db, written in calls if place not in RUNNERS and (file, line) != passed_on[0][:2]]
    assert unlisted == []


def test_every_place_that_queues_a_job_hands_over_its_own_session():
    assert [f"{file}:{line}" for file, line, _place, has_db, _written in _queue_calls() if not has_db] == []


def test_the_queue_only_writes_through_the_session_it_is_handed_when_a_job_is_queued():
    """A caller with unsaved changes holds the database's write lock: a second connection writing would wait on it."""
    source = (BACKEND / "core" / "job_queue.py").read_text()
    tree = ast.parse(source)
    manager = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "JobQueueManager")
    for name in ("submit", "cancel"):
        method = next(node for node in manager.body if isinstance(node, ast.FunctionDef) and node.name == name)
        assert "SessionLocal" not in ast.unparse(method)
