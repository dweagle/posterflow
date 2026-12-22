"""Workflow Detect Unmatched step: one slot-aware pass covers posters AND artwork.

There's no per-asset selection anymore — the step is simply enabled or not, and it runs the
single unified detector (run_unmatched_detection_background_job), which handles posters and
artwork in one pass.
"""

import pytest

from models.job import Job, JOB_STATUS_COMPLETED, JOB_STATUS_FAILED, update_job_state
import modules.flow as flow_module


def _flow_config(detect_unmatched):
    """Only the detect step runs; everything else is off."""
    return {
        "sync_drives": {"enabled": False, "stop_on_error": True},
        "rename_assets": {"enabled": False, "stop_on_error": True},
        "detect_unmatched": detect_unmatched,
        "border_replacer": {"enabled": False, "stop_on_error": True},
        "asset_upload": {"enabled": False, "stop_on_error": False},
        "cleanup_assets": {"enabled": False, "delete_unknown": False},
    }


@pytest.fixture
def run_flow(test_db, monkeypatch):
    ran = []

    def _promote(db, job, child_id, lo, hi, msg, runner, *args):
        ran.append("detect")
        child = db.query(Job).filter(Job.id == child_id).first()
        update_job_state(db, child, status=JOB_STATUS_COMPLETED, progress=100, message="stubbed")
        return {}

    monkeypatch.setattr(flow_module, "_promote_child_progress_to_parent", _promote)
    monkeypatch.setattr(flow_module, "SessionLocal", lambda: test_db)
    monkeypatch.setattr(test_db, "close", lambda: None, raising=False)

    def _go(steps):
        job = Job(job_type="workflow", status="pending", progress=0, message="Queued")
        test_db.add(job)
        test_db.commit()
        test_db.refresh(job)
        flow_module.run_flow_background_job(job.id, dry_run=False, config_override=steps)
        return test_db.query(Job).filter(Job.id == job.id).first()

    return {"go": _go, "ran": ran}


def test_enabled_runs_one_unified_detect(test_db, run_flow):
    steps = _flow_config({"enabled": True, "stop_on_error": True})

    job = run_flow["go"](steps)

    assert run_flow["ran"] == ["detect"]
    assert job.status == "completed"


def test_disabled_detects_nothing(test_db, run_flow):
    steps = _flow_config({"enabled": False, "stop_on_error": True})

    run_flow["go"](steps)

    assert run_flow["ran"] == []


def test_legacy_posters_artwork_keys_are_ignored(test_db, run_flow):
    """Configs saved before the toggles were removed may still carry posters/artwork keys;
    they're ignored now — the step just runs the one unified detector."""
    steps = _flow_config({"enabled": True, "stop_on_error": True, "posters": True, "artwork": False})

    run_flow["go"](steps)

    assert run_flow["ran"] == ["detect"]


def test_detection_failure_stops_the_workflow_when_asked(test_db, monkeypatch):
    """Detection raises when nothing has been organized yet; with stop_on_error that must
    fail the run rather than be swallowed."""
    steps = _flow_config({"enabled": True, "stop_on_error": True})

    def _promote(db, job, child_id, lo, hi, msg, runner, *args):
        raise RuntimeError("Destination directory does not exist")

    monkeypatch.setattr(flow_module, "_promote_child_progress_to_parent", _promote)
    monkeypatch.setattr(flow_module, "SessionLocal", lambda: test_db)
    monkeypatch.setattr(test_db, "close", lambda: None, raising=False)

    job = Job(job_type="workflow", status="pending", progress=0, message="Queued")
    test_db.add(job)
    test_db.commit()
    test_db.refresh(job)

    result = flow_module.run_flow_background_job(job.id, dry_run=False, config_override=steps)

    assert result["success"] is False
    assert [f["job"] for f in result["jobs_failed"]] == ["detect_unmatched"]


def test_a_step_saved_without_its_stop_choice_stops_the_run_as_a_new_one_would(test_db, monkeypatch):
    def _promote(db, job, child_id, lo, hi, msg, runner, *args):
        raise RuntimeError("Destination directory does not exist")

    monkeypatch.setattr(flow_module, "_promote_child_progress_to_parent", _promote)
    monkeypatch.setattr(flow_module, "SessionLocal", lambda: test_db)
    monkeypatch.setattr(test_db, "close", lambda: None, raising=False)

    job = Job(job_type="workflow", status="pending", progress=0, message="Queued")
    test_db.add(job)
    test_db.commit()
    test_db.refresh(job)

    result = flow_module.run_flow_background_job(job.id, dry_run=False, config_override={"detect_unmatched": {"enabled": True}})

    assert result["success"] is False
    assert [f["job"] for f in result["jobs_failed"]] == ["detect_unmatched"]


def _summary_embeds(test_db, monkeypatch, steps, *, stats=None, error=None):
    """Run the workflow with a stubbed detect child and return the summary embeds it sent."""
    def _promote(db, job, child_id, lo, hi, msg, runner, *args):
        child = db.query(Job).filter(Job.id == child_id).first()
        if error:
            update_job_state(db, child, status=JOB_STATUS_FAILED, error=error)
            return None
        update_job_state(db, child, status=JOB_STATUS_COMPLETED, progress=100, message="stubbed")
        return stats

    sent: list = []
    monkeypatch.setattr(flow_module, "_promote_child_progress_to_parent", _promote)
    monkeypatch.setattr(flow_module, "send_workflow_summary", lambda db, embeds: sent.extend(embeds))
    monkeypatch.setattr(flow_module, "SessionLocal", lambda: test_db)
    monkeypatch.setattr(test_db, "close", lambda: None, raising=False)

    job = Job(job_type="workflow", status="pending", progress=0, message="Queued")
    test_db.add(job)
    test_db.commit()
    test_db.refresh(job)
    flow_module.run_flow_background_job(job.id, dry_run=False, config_override=steps)
    return sent


def test_summary_section_reports_only_what_this_run_checked(test_db, monkeypatch):
    steps = _flow_config({"enabled": True, "stop_on_error": True})
    stats = {
        "artwork_missing": 5,
        "artwork": {"logo": {"missing": 2, "total": 10}, "card": {"missing": 3, "total": 40}},
    }

    embeds = _summary_embeds(test_db, monkeypatch, steps, stats=stats)

    section = next(e for e in embeds if e["title"] == "Unmatched Assets Summary")
    assert section["description"] == "5 missing artwork"
    assert [f["name"] for f in section["fields"]] == ["Logo", "Episode cards"]
    assert section["fields"][1]["value"] == "3 missing of 40"


def test_failed_detection_is_reported_as_an_error_section(test_db, monkeypatch):
    steps = _flow_config({"enabled": True, "stop_on_error": False})

    embeds = _summary_embeds(test_db, monkeypatch, steps, error="Destination directory does not exist")

    titles = [e["title"] for e in embeds]
    assert "Unmatched Assets Summary" not in titles
    failed = next(e for e in embeds if e["title"] == "Detect Unmatched Failed")
    assert failed["event_type"] == "error"
    assert "Destination directory does not exist" in failed["description"]
