from datetime import datetime, timedelta, timezone
import json

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from database import Base
from models.drive import Drive
from models.job import Job, prune_job_history, update_job_state
from models.setting import Setting


def test_list_jobs_returns_recent_first(client, test_db):
    """Jobs list should return most recent jobs first."""
    now = datetime.now(timezone.utc)
    old_job = Job(
        job_type="Old Job",
        status="completed",
        progress=100,
        message="done",
        started_at=now - timedelta(minutes=5),
    )
    new_job = Job(
        job_type="New Job",
        status="running",
        progress=10,
        message="working",
        started_at=now,
    )
    test_db.add(old_job)
    test_db.commit()
    test_db.add(new_job)
    test_db.commit()

    response = client.get("/api/jobs/")
    assert response.status_code == 200
    data = response.json()
    assert isinstance(data, list)
    assert len(data) >= 2
    assert data[0]["job_type"] == "New Job"


def test_get_job_returns_404_for_missing_job(client):
    """Fetching a non-existent job should return 404."""
    response = client.get("/api/jobs/999999")
    assert response.status_code == 404
    assert response.json()["detail"] == "Job not found"


def test_start_sync_rejects_nonexistent_drive(client):
    """Sync should fail when drive does not exist."""
    response = client.post("/api/jobs/sync", json={"drive_id": 999999})
    assert response.status_code == 404
    assert response.json()["detail"] == "Drive not found"


def test_start_sync_rejects_unsubscribed_drive(client, test_db):
    """Sync should fail for unsubscribed drives."""
    drive = Drive(
        name="Unsubscribed",
        drive_id="unsub-drive-1",
        style_type="MM2K",
        subscribed=False,
    )
    test_db.add(drive)
    test_db.commit()
    test_db.refresh(drive)

    response = client.post("/api/jobs/sync", json={"drive_id": drive.id})
    assert response.status_code == 400
    assert response.json()["detail"] == "Drive not subscribed"


def test_start_sync_all_rejects_without_subscribed_drives(client):
    """Sync-all should fail when there are no subscribed drives."""
    response = client.post("/api/jobs/sync-all")
    assert response.status_code == 400
    assert response.json()["detail"] == "No subscribed drives found"


def test_start_sync_creates_pending_job(client, test_db, monkeypatch):
    """Sync start should create a pending job and queue it."""
    drive = Drive(
        name="Subscribed",
        drive_id="sub-drive-1",
        style_type="MM2K",
        subscribed=True,
    )
    test_db.add(drive)
    test_db.commit()
    test_db.refresh(drive)

    queued_calls: list[int] = []

    def _fake_submit(_fn, job_id, *args, **_kwargs):
        queued_calls.append(job_id)

    monkeypatch.setattr("api.jobs.job_queue.submit", _fake_submit)

    response = client.post("/api/jobs/sync", json={"drive_id": drive.id})
    assert response.status_code == 200
    data = response.json()
    assert (data["job_type"], data["target"]) == ("sync_one", drive.name)
    assert data["status"] == "pending"
    assert isinstance(data["id"], int)
    assert queued_calls == [data["id"]]


def test_start_sync_all_creates_pending_job(client, test_db, monkeypatch):
    """Sync-all start should create a pending job and queue it."""
    drive_one = Drive(
        name="Drive One",
        drive_id="sync-all-1",
        style_type="MM2K",
        subscribed=True,
    )
    drive_two = Drive(
        name="Drive Two",
        drive_id="sync-all-2",
        style_type="CL2K",
        subscribed=True,
    )
    test_db.add(drive_one)
    test_db.add(drive_two)
    test_db.commit()

    queued_calls: list[int] = []

    def _fake_submit(_fn, job_id, *args, **_kwargs):
        queued_calls.append(job_id)

    monkeypatch.setattr("api.jobs.job_queue.submit", _fake_submit)

    response = client.post("/api/jobs/sync-all")
    assert response.status_code == 200
    data = response.json()
    assert (data["job_type"], data["target"]) == ("sync_all", "all 2 drives")
    assert data["status"] == "pending"
    assert isinstance(data["id"], int)
    assert queued_calls == [data["id"]]


def test_cancel_pending_job_marks_cancelled(client, test_db):
    """Cancelling a queued job should finalize it as 'cancelled' immediately."""
    job = Job(job_type="sync_all", status="pending", progress=0, message="Queued")
    test_db.add(job)
    test_db.commit()
    test_db.refresh(job)

    response = client.post(f"/api/jobs/{job.id}/cancel")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "cancelled"

    test_db.expire_all()
    refreshed = test_db.query(Job).filter(Job.id == job.id).first()
    assert refreshed.status == "cancelled"
    assert refreshed.completed_at is not None


def test_cancel_running_job_tells_its_process_to_stop(client, test_db, monkeypatch):
    """Cancelling a running job should pass the stop on to its process, not finalize it here."""
    job = Job(job_type="workflow", status="running", progress=42, message="working")
    test_db.add(job)
    test_db.commit()
    test_db.refresh(job)
    told = []
    monkeypatch.setattr("api.jobs.job_queue.stop", told.append)

    response = client.post(f"/api/jobs/{job.id}/cancel")
    assert response.status_code == 200
    data = response.json()
    # Still running from the API's perspective — the worker finalizes it.
    assert (data["status"], data["message"]) == ("running", "Stopping…")
    assert told == [job.id]


def test_cancel_terminal_job_rejected(client, test_db):
    """Cancelling an already-finished job should return 400."""
    job = Job(job_type="sync_all", status="completed", progress=100, message="done")
    test_db.add(job)
    test_db.commit()
    test_db.refresh(job)

    response = client.post(f"/api/jobs/{job.id}/cancel")
    assert response.status_code == 400


def test_cancel_missing_job_returns_404(client):
    """Cancelling a non-existent job should return 404."""
    response = client.post("/api/jobs/999999/cancel")
    assert response.status_code == 404
    assert response.json()["detail"] == "Job not found"


def test_delete_job_success(client, test_db):
    """Deleting an existing job should return success message."""
    job = Job(job_type="Delete Me", status="completed", progress=100, message="done")
    test_db.add(job)
    test_db.commit()
    test_db.refresh(job)

    response = client.delete(f"/api/jobs/{job.id}")
    assert response.status_code == 200
    assert response.json() == {"message": "Job deleted"}


def test_delete_job_404_for_missing_job(client):
    """Deleting a missing job should return 404."""
    response = client.delete("/api/jobs/999999")
    assert response.status_code == 404
    assert response.json()["detail"] == "Job not found"


def test_prune_job_history_removes_old_finished_runs_saved_without_a_finish_time(test_db):
    now = datetime.now(timezone.utc)
    old, recent = now - timedelta(days=40), now - timedelta(days=2)
    runs = {
        "old completed": Job(job_type="sync_one", status="completed", started_at=old),
        "old cancelled": Job(job_type="sync_one", status="cancelled", started_at=old),
        "old failed": Job(job_type="sync_one", status="failed", started_at=old),
        "recent completed": Job(job_type="sync_one", status="completed", started_at=recent),
        # a run still going has no finish time either, and stays
        "old running": Job(job_type="sync_one", status="running", started_at=old),
        "old pending": Job(job_type="sync_one", status="pending", started_at=old),
    }
    test_db.add_all(runs.values())
    test_db.commit()
    ids = {name: run.id for name, run in runs.items()}

    deleted = prune_job_history(test_db)

    left = {name for name, run_id in ids.items() if test_db.query(Job).filter(Job.id == run_id).first()}
    assert deleted == 3
    assert left == {"recent completed", "old running", "old pending"}


def test_prune_job_history_applies_age_and_per_type_cap(test_db):
    """Pruning should delete aged rows and cap terminal rows per exact job_type."""
    now = datetime.now(timezone.utc)

    stale_completed = Job(
        job_type="Retention Completed",
        status="completed",
        progress=100,
        message="old-completed",
        started_at=now - timedelta(days=20),
        completed_at=now - timedelta(days=20),
    )
    stale_failed = Job(
        job_type="Retention Failed",
        status="failed",
        progress=100,
        error="old-failed",
        started_at=now - timedelta(days=30),
        completed_at=now - timedelta(days=30),
    )
    test_db.add_all([stale_completed, stale_failed])

    capped_jobs = []
    for index in range(55):
        capped_jobs.append(
            Job(
                job_type="Cap Type",
                status="completed",
                progress=100,
                message=f"cap-{index}",
                started_at=now - timedelta(minutes=index + 1),
                completed_at=now - timedelta(minutes=index + 1),
            )
        )
    test_db.add_all(capped_jobs)

    running_job = Job(
        job_type="Cap Type",
        status="running",
        progress=50,
        message="still-running",
        started_at=now,
    )
    test_db.add(running_job)
    test_db.commit()

    deleted = prune_job_history(
        test_db,
        keep_completed_days=7,
        keep_failed_days=14,
        max_per_job_type=50,
    )
    assert deleted >= 7

    assert test_db.query(Job).filter(Job.message == "old-completed").first() is None
    assert test_db.query(Job).filter(Job.error == "old-failed").first() is None

    cap_count = test_db.query(Job).filter(Job.job_type == "Cap Type", Job.status == "completed").count()
    assert cap_count == 50

    still_running = test_db.query(Job).filter(Job.job_type == "Cap Type", Job.status == "running").count()
    assert still_running == 1


def test_a_finished_job_with_no_history_to_prune_leaves_the_database_free_to_write(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'jobs.db'}", connect_args={"timeout": 1})
    Base.metadata.create_all(bind=engine, tables=[Job.__table__])
    Session = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    finishing, other = Session(), Session()
    try:
        finishing.add_all([Job(job_type="sync_one", status="running"), Job(job_type="sync_one", status="pending")])
        finishing.commit()
        running, waiting_job = finishing.query(Job).order_by(Job.id).all()
        waiting = waiting_job.id

        update_job_state(finishing, running, status="completed", completed_at=datetime.now(timezone.utc))  # its session stays open

        other.query(Job).filter(Job.id == waiting).update({"status": "running"})
        other.commit()
        assert other.query(Job.status).filter(Job.id == waiting).scalar() == "running"
    finally:
        finishing.close()
        other.close()
        engine.dispose()


def test_start_idarr_accepts_scoped_source_filenames(client, test_db, monkeypatch, tmp_path):
    """IDarr start should pass sanitized source_filenames into queued job config."""
    source_dir = tmp_path / "idarr-source"
    source_dir.mkdir(parents=True, exist_ok=True)

    payload = {
        "sync_targets": [
            {
                "label": "Drive 1",
                "personal_drive_id": "drive-1",
                "source_dir": str(source_dir),
            }
        ],
    }
    test_db.add(Setting(key="maker_tools_idarr_config", value=json.dumps(payload)))
    test_db.add(Setting(key="tmdb_api_key", value="tmdb-test-key"))
    test_db.commit()

    queued_payloads: list[dict] = []

    def _fake_submit(_fn, _job_id, *_args, **_kwargs):
        queued_payloads.append(dict(_args[-1]))

    monkeypatch.setattr("api.jobs.job_queue.submit", _fake_submit)

    response = client.post(
        "/api/jobs/idarr",
        json={
            "dry_run": False,
            "sync_target_index": 0,
            "source_filenames": ["poster-one.jpg", "../poster-two.png", "POSTER-ONE.jpg", ""],
        },
    )

    assert response.status_code == 200
    assert queued_payloads
    queued_config = queued_payloads[0]
    assert queued_config.get("source_filenames") == ["poster-one.jpg", "poster-two.png"]
    assert queued_config.get("tmdb_api_key") == "tmdb-test-key"  # the saved key goes with the job


def test_start_idarr_targeted_queues_behind_active_job_but_full_run_blocked(client, test_db, monkeypatch, tmp_path):
    """With an IDarr job already active, a targeted run (source_filenames) queues,
    while a duplicate full run is still refused with 409."""
    source_dir = tmp_path / "idarr-source"
    source_dir.mkdir(parents=True, exist_ok=True)

    payload = {
        "sync_targets": [
            {
                "label": "Drive 1",
                "personal_drive_id": "drive-1",
                "source_dir": str(source_dir),
            }
        ],
    }
    test_db.add(Setting(key="maker_tools_idarr_config", value=json.dumps(payload)))
    test_db.add(Setting(key="tmdb_api_key", value="tmdb-test-key"))
    test_db.add(Job(job_type="idarr", status="running", progress=50, message="busy"))
    test_db.commit()

    monkeypatch.setattr("api.jobs.job_queue.submit", lambda *_a, **_k: None)

    targeted = client.post(
        "/api/jobs/idarr",
        json={"dry_run": False, "sync_target_index": 0, "source_filenames": ["poster-one.jpg"]},
    )
    assert targeted.status_code == 200

    full = client.post("/api/jobs/idarr", json={"dry_run": False, "sync_target_index": 0})
    assert full.status_code == 409
    assert "already" in full.json()["detail"]


def test_recent_jobs_snapshot_rows(test_db, monkeypatch):
    from api import jobs as jobs_module
    now = datetime.now(timezone.utc)
    test_db.add_all([
        Job(job_type="sync_all", status="running", progress=40, message="Working", started_at=now),
        Job(job_type="Rename", status="completed", progress=100, message="Done",
            started_at=now - timedelta(minutes=1), completed_at=now - timedelta(seconds=30)),
        Job(job_type="Cleanup", status="completed", progress=100, message="Old",
            started_at=now - timedelta(hours=1), completed_at=now - timedelta(minutes=10)),
    ])
    test_db.commit()
    monkeypatch.setattr(jobs_module, "SessionLocal", lambda: test_db)

    rows = jobs_module._recent_jobs_snapshot()
    assert [(r["job_type"], r["status"]) for r in rows] == [("sync_all", "running"), ("Rename", "completed")]
    assert rows[0]["progress"] == 40
    assert rows[0]["error"] is None



def _freeze_progress_clock(monkeypatch):
    """Put throttle_progress on a clock the test moves by hand (a one-item list)."""
    from types import SimpleNamespace
    import models.job as job_module

    clock = [100.0]
    monkeypatch.setattr(job_module, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(job_module.settings, "job_ws_poll_interval_active", 0.2)
    return clock


def _report_every_item(progress, items=1000):
    for n in range(1, items + 1):
        progress("processing", n, items, f"Item {n}")


def test_throttle_progress_passes_one_report_per_percent_step_in_a_fast_loop(monkeypatch):
    from models.job import throttle_progress

    _freeze_progress_clock(monkeypatch)
    passed = []
    _report_every_item(throttle_progress(lambda phase, current, total, message: passed.append((current, message))))

    assert [int((current / 1000) * 100) for current, _ in passed] == list(range(0, 101))
    assert passed[0] == (1, "Item 1")
    assert passed[-1] == (1000, "Item 1000")


def test_throttle_progress_passes_a_report_once_the_read_interval_has_gone_by(monkeypatch):
    from models.job import throttle_progress

    clock = _freeze_progress_clock(monkeypatch)
    passed = []
    report = throttle_progress(lambda phase, current, total, message: passed.append((current, message)))

    report("processing", 1, 100000, "Item 1")
    clock[0] += 0.15
    report("processing", 2, 100000, "Item 2")
    clock[0] += 0.15
    report("processing", 3, 100000, "Item 3")

    assert passed == [(1, "Item 1"), (3, "Item 3")]


def test_plex_walking_tools_pass_on_one_progress_report_per_percent_step(test_db, monkeypatch):
    from types import SimpleNamespace
    from modules import tools as tools_module

    _freeze_progress_clock(monkeypatch)
    cleanup_stats = {"problems": {}, "stopped": [], "skipped": [], "instances": 1, "unwritable": 0, "plex_pruned": 0, "plex_freed_bytes": 0}
    fake = SimpleNamespace(
        plex_cleanup=lambda progress, **kwargs: _report_every_item(progress) or cleanup_stats,
        reset_posters=lambda progress, **kwargs: _report_every_item(progress) or {"reset": 0, "already": 0, "failed": 0},
    )
    monkeypatch.setattr(tools_module, "PosterTools", lambda db: fake)

    for execute in (tools_module._plex_cleanup, tools_module._reset_posters("plex")):
        passed = []
        execute(test_db, lambda *report: passed.append(report), None, True, {"kinds": ["poster"]})
        assert len(passed) == 101


def test_overlays_job_writes_progress_once_per_percent_step(test_db, monkeypatch):
    from types import SimpleNamespace
    from models.job import JOB_TYPE_OVERLAYS, create_job
    from modules import overlays as overlays_module
    import services.overlays.server as server_module

    _freeze_progress_clock(monkeypatch)
    stats = {"applied": 0, "refreshed": 0, "restored": 0, "current": 1000, "no_poster": 0, "failed": 0}
    engine = SimpleNamespace(run=lambda progress, **kwargs: _report_every_item(progress) or stats, flush=lambda: None, log_summary=lambda: None)
    monkeypatch.setattr(server_module, "build_server_engine", lambda db: engine)
    monkeypatch.setattr(overlays_module, "SessionLocal", lambda: test_db)
    writes = []
    write = overlays_module.update_job_state
    monkeypatch.setattr(overlays_module, "update_job_state", lambda db, job, **fields: (writes.append(fields), write(db, job, **fields))[1])
    job = create_job(test_db, job_type=JOB_TYPE_OVERLAYS, message="queued")
    db_close = test_db.close
    monkeypatch.setattr(test_db, "close", lambda: None)
    try:
        overlays_module.run_overlays_background_job(job.id, dry_run=True)
    finally:
        monkeypatch.setattr(test_db, "close", db_close)

    assert len([fields for fields in writes if str(fields.get("message", "")).startswith("Item ")]) == 101
    assert test_db.query(Job).filter(Job.id == job.id).one().status == "completed"


# What the routes answer, field for field


def test_a_job_is_answered_with_these_fields_and_no_others(client, test_db):
    job = Job(job_type="sync_all", target="All Drives", status="running", progress=40, message="Syncing", started_at=datetime(2026, 12, 20, 6, 30, tzinfo=timezone.utc))
    test_db.add(job)
    test_db.commit()

    answered = client.get(f"/api/jobs/{job.id}").json()

    assert answered == {
        "id": job.id,
        "job_type": "sync_all",
        "target": "All Drives",
        "status": "running",
        "progress": 40,
        "message": "Syncing",
        "error": None,
        "started_at": answered["started_at"],
        "completed_at": None,
    }
    assert answered["started_at"].startswith("2026-12-20T06:30:00")
    assert client.get("/api/jobs/").json() == [answered]


def test_the_workflow_timeline_says_so_when_the_log_has_no_run(client, monkeypatch, tmp_path):
    import api.jobs as jobs_module

    log = tmp_path / "workflow.log"
    monkeypatch.setattr(jobs_module, "_workflow_log_path", lambda: log)

    assert client.get("/api/jobs/workflow/last-run-timeline").json() == {
        "available": False,
        "source": str(log),
        "timeline": [],
        "message": "No workflow timeline found in log file.",
    }


def test_the_workflow_timeline_lists_the_last_runs_steps(client, monkeypatch, tmp_path):
    import api.jobs as jobs_module

    log = tmp_path / "workflow.log"
    log.write_text(
        "26/12/20 06:30:00 | INFO    | [WORKFLOW ] ▶ JOB STARTED: Workflow\n"
        "26/12/20 06:30:00 | INFO    | [WORKFLOW ] → Step 1/6: Running IDarr rename\n"
        "26/12/20 06:30:05 | INFO    | [  IDARR  ] a line that is not a step\n"
        "26/12/20 06:31:10 | INFO    | [WORKFLOW ] → Step 2/6: Syncing drives\n"
        "26/12/20 06:35:00 | INFO    | [WORKFLOW ] ✓ Workflow completed\n"
    )
    monkeypatch.setattr(jobs_module, "_workflow_log_path", lambda: log)

    assert client.get("/api/jobs/workflow/last-run-timeline").json() == {
        "available": True,
        "source": str(log),
        "points": 3,
        "duration_seconds": 300,
        "timeline": [
            {"timestamp": "2026-12-20T06:30:00+00:00", "elapsed_seconds": 0, "message": "→ Step 1/6: Running IDarr rename"},
            {"timestamp": "2026-12-20T06:31:10+00:00", "elapsed_seconds": 70, "message": "→ Step 2/6: Syncing drives"},
            {"timestamp": "2026-12-20T06:35:00+00:00", "elapsed_seconds": 300, "message": "✓ Workflow completed"},
        ],
    }

