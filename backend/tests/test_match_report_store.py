"""A finished match report is kept on its own job record for an hour, in the form the page is sent."""
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from models.job import JOB_STATUS_COMPLETED, JOB_STATUS_RUNNING, JOB_TYPE_MATCH_REPORT, Job, create_job, update_job_state
from services import match_report_store as store

NOW = datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc)
HOUR = timedelta(seconds=store.REPORT_TTL_SECONDS)


def _finished(db, payload, *, at=NOW):
    job = create_job(db, job_type=JOB_TYPE_MATCH_REPORT, message="queued", status=JOB_STATUS_RUNNING)
    store.store_report(db, job, payload, now=at)
    update_job_state(db, job, status=JOB_STATUS_COMPLETED, progress=100, completed_at=at)
    return job


def test_store_and_read_back(test_db):
    job = _finished(test_db, {"report_text": "hello", "report": {"verdicts": [{"drive": "Solen", "matched": False}]}})
    other = create_job(test_db, job_type=JOB_TYPE_MATCH_REPORT, message="ready", status=JOB_STATUS_COMPLETED)

    test_db.expire_all()
    assert store.get_report(job, now=NOW + timedelta(minutes=10)) == {"report_text": "hello", "report": {"verdicts": [{"drive": "Solen", "matched": False}]}}
    assert store.get_report(other, now=NOW) is None


def test_the_report_is_on_the_jobs_own_record_not_in_the_apps_memory(test_db):
    job = _finished(test_db, {"report_text": "hello"})

    saved = test_db.query(Job.result).filter(Job.id == job.id).scalar()
    assert json.loads(saved) == {"report_text": "hello"}


def test_a_report_is_kept_in_the_form_the_page_is_sent(test_db):
    """What a response would turn into text or a list is stored that way, so the page gets what it always got."""
    job = _finished(test_db, {"found_at": NOW, "folder": Path("/posters/Solen"), "ids": (1, 2), "kinds": {"logo"}})

    assert store.get_report(job, now=NOW + timedelta(minutes=1)) == {
        "found_at": "2026-12-19T12:00:00+00:00", "folder": "/posters/Solen", "ids": [1, 2], "kinds": ["logo"]}


def test_reports_expire_after_ttl(test_db):
    job = _finished(test_db, {"report_text": "hello"})

    assert store.get_report(job, now=NOW + HOUR - timedelta(seconds=1)) is not None
    assert store.get_report(job, now=NOW + HOUR) is None


def test_a_job_that_has_not_ended_has_no_report_to_read(test_db):
    job = create_job(test_db, job_type=JOB_TYPE_MATCH_REPORT, message="queued", status=JOB_STATUS_RUNNING)
    store.store_report(test_db, job, {"report_text": "hello"}, now=NOW)
    test_db.commit()

    assert store.get_report(job, now=NOW) is None


def test_storing_prunes_stale_entries(test_db):
    old = _finished(test_db, {"a": 1})
    fresh = _finished(test_db, {"b": 2}, at=NOW + HOUR - timedelta(minutes=5))
    newest = _finished(test_db, {"c": 3}, at=NOW + HOUR + timedelta(seconds=10))

    test_db.expire_all()
    assert (old.result, old.status) == (None, JOB_STATUS_COMPLETED)  # the report is dropped, the job's record stays
    assert store.get_report(fresh, now=NOW + HOUR + timedelta(seconds=10)) == {"b": 2}
    assert store.get_report(newest, now=NOW + HOUR + timedelta(seconds=10)) == {"c": 3}
