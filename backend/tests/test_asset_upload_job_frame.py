"""The start and end the three upload jobs share: a missing job, a failure and a stop are handled
in one place, each job under its own names. And the progress they report to their job."""

import ast
import inspect
from types import SimpleNamespace

import pytest

import modules.upload as upload_module
from core.job_cancel import JobCancelled
from models.job import Job

CLEANUP = [
    "finish_overlays", "invalidate_preflight_cache", "invalidate_local_assets_cache",
    "invalidate_arr_availability_cache", "invalidate_record_cache",
]
_ALIEN = {"title": "Alien", "media_type": "movie", "rename_before_upload": False}
# What each job is called: its log, its log section, its lines for a missing job and a failure,
# the start of a failed job's message, and its name in a failure notification (None sends none).
JOBS = {
    "full": SimpleNamespace(
        run=lambda job_id: upload_module.run_asset_upload_background_job(job_id),
        log="Asset Upload", section="Asset Upload", missing="Asset upload job", failure="Asset upload job failed",
        failed="Asset upload failed", source="asset_upload.full", fields=["Job ID"],
    ),
    "webhook": SimpleNamespace(
        run=lambda job_id: upload_module.run_plex_webhook_background_job(job_id, dict(_ALIEN), False, False, 2, 0),
        log="Asset Upload Webhook", section="Webhook Upload", missing="Webhook job", failure="Webhook upload failed",
        failed="Webhook upload failed", source="asset_upload.webhook", fields=["Media", "Title", "Job ID"],
    ),
    "single": SimpleNamespace(
        run=lambda job_id: upload_module.run_plex_single_manual_background_job(job_id, dict(_ALIEN)),
        log="Asset Upload Single", section="Single Upload", missing="Single upload job", failure="Single upload failed",
        failed="Single upload failed", source=None, fields=[],
    ),
}


class _Stage:
    """A queued job and stand-ins for what an upload job touches, each noting what it was asked."""

    def __init__(self, test_db, monkeypatch, service_error=None, cleanup_error=None):
        self.db = test_db
        self.logs, self.errors, self.sections, self.sent, self.major, self.late, self.closed = [], [], [], [], [], [], []
        self.rollbacks, self.closes, self.started = [], [], []
        self.service_calls: list = []
        stage = self

        class _Service:
            def __init__(self, _db, **_options):
                pass

            def __getattr__(self, name):
                def call(*_args, **_kwargs):
                    stage.service_calls.append(name)
                    if name in CLEANUP:
                        if cleanup_error:
                            raise cleanup_error
                    elif service_error:
                        raise service_error
                return call

        job = Job(job_type="asset_upload", status="pending", progress=0, message="Queued")
        test_db.add(job)
        test_db.commit()
        self.job_id = job.id
        monkeypatch.setattr(upload_module, "SessionLocal", lambda: test_db)
        # The test session lives inside one outer transaction: a real rollback would take the job with it
        monkeypatch.setattr(test_db, "rollback", lambda: self.rollbacks.append("rollback"))
        monkeypatch.setattr(test_db, "close", lambda: self.closes.append("close"))
        monkeypatch.setattr(upload_module, "AssetUploadService", _Service)
        monkeypatch.setattr(upload_module, "add_job_log_handler", lambda *args: self.logs.append(args) or 42)
        monkeypatch.setattr(upload_module, "remove_job_log_handler", lambda *args, **kwargs: self.closed.append((args, kwargs)))
        monkeypatch.setattr(upload_module, "log_error", lambda _tag, message, **_kwargs: self.errors.append(message))
        monkeypatch.setattr(upload_module, "log_section_start", lambda _tag, name: self.started.append(name))
        monkeypatch.setattr(upload_module, "log_section_end", lambda _tag, name: self.sections.append(name))
        monkeypatch.setattr(upload_module, "send_notification", lambda _db, **kwargs: self.sent.append(kwargs))
        monkeypatch.setattr(upload_module, "send_major_error_notification", lambda _db, **kwargs: self.major.append(kwargs))
        monkeypatch.setattr(upload_module, "_queue_late_episodes", lambda _db, _payload, **kwargs: self.late.append(kwargs))

    def job(self):
        self.db.expire_all()
        return self.db.query(Job).filter(Job.id == self.job_id).one()

    def ended(self, *, success):
        """The job's log was closed with this outcome, and its session once."""
        return self.closed == [((42, "asset_upload"), {"success": success})] and self.closes == ["close"]


@pytest.mark.parametrize("name", list(JOBS))
def test_a_job_that_is_gone_is_logged_and_nothing_runs(test_db, monkeypatch, name):
    job, stage = JOBS[name], _Stage(test_db, monkeypatch)

    assert job.run(stage.job_id + 500) is None

    assert stage.errors == [f"{job.missing} {stage.job_id + 500} not found in database"]
    assert stage.logs == [("asset_upload", stage.job_id + 500, job.log)]
    assert stage.ended(success=False)
    assert stage.service_calls == [] and stage.sent == [] and stage.started == [] and stage.job().status == "pending"


@pytest.mark.parametrize("name", list(JOBS))
def test_a_failure_is_logged_sent_and_recorded_on_the_job(test_db, monkeypatch, name):
    job, stage = JOBS[name], _Stage(test_db, monkeypatch, service_error=RuntimeError("server gone"))

    assert job.run(stage.job_id) is None

    assert stage.started == [f"{job.section} Job {stage.job_id}"]
    assert [message.split("\n")[0] for message in stage.errors] == [f"{job.failure}: server gone"]
    failed = stage.job()
    assert (failed.status, failed.error, failed.progress) == ("failed", "server gone", 100)
    assert failed.message.startswith(job.failed) and failed.message.endswith("server gone")
    if job.source:
        assert [(sent["title"], sent["event_type"], sent["description"]) for sent in stage.sent] == [("Asset Upload Failed", "error", "server gone")]
        assert [field["name"] for field in stage.sent[0]["fields"]] == job.fields
        assert stage.sent[0]["fields"][-1]["value"] == str(stage.job_id)
        assert stage.major == [{"source": job.source, "message": "server gone", "job_id": stage.job_id}]
    else:
        assert stage.sent == [] and stage.major == []
    assert stage.service_calls[-5:] == CLEANUP
    assert stage.ended(success=False)
    assert stage.late == ([{"settled": False, "stopped": False, "job_args": (False, False, 2, 0)}] if name == "webhook" else [])


@pytest.mark.parametrize("name", list(JOBS))
def test_a_failure_that_cannot_be_recorded_is_logged_under_the_job_s_name(test_db, monkeypatch, name):
    job, stage = JOBS[name], _Stage(test_db, monkeypatch, service_error=RuntimeError("server gone"))
    real = upload_module.update_job_state

    def write(db, row, **state):
        if state.get("status") == "failed":
            raise RuntimeError("database is locked")
        real(db, row, **state)

    monkeypatch.setattr(upload_module, "update_job_state", write)

    assert job.run(stage.job_id) is None

    assert [message.split("\n")[0] for message in stage.errors] == [
        f"{job.failure}: server gone",
        f"Failed to update {job.section.lower()} job status: database is locked",
    ]
    assert stage.ended(success=False)


def test_a_failed_webhook_names_its_title(test_db, monkeypatch):
    stage = _Stage(test_db, monkeypatch, service_error=RuntimeError("server gone"))

    JOBS["webhook"].run(stage.job_id)

    assert [(field["name"], field["value"]) for field in stage.sent[0]["fields"][:2]] == [("Media", "movie"), ("Title", "Alien")]


def test_a_failed_full_run_inside_the_workflow_sends_nothing(test_db, monkeypatch):
    stage = _Stage(test_db, monkeypatch, service_error=RuntimeError("server gone"))

    upload_module.run_asset_upload_background_job(stage.job_id, skip_discord=True)

    assert stage.sent == [] and stage.major == [] and stage.job().status == "failed"


@pytest.mark.parametrize("name", list(JOBS))
def test_a_stop_is_recorded_and_passed_on(test_db, monkeypatch, name):
    job, stage = JOBS[name], _Stage(test_db, monkeypatch, service_error=JobCancelled())

    with pytest.raises(JobCancelled):
        job.run(stage.job_id)

    assert stage.job().status == "cancelled" and stage.rollbacks
    assert stage.sections == [f"{job.section} Stopped"]
    assert stage.errors == [] and stage.sent == [] and stage.major == []
    assert stage.service_calls[-5:] == CLEANUP
    assert stage.ended(success=False)
    assert stage.late == ([{"settled": False, "stopped": True, "job_args": (False, False, 2, 0)}] if name == "webhook" else [])


@pytest.mark.parametrize("path", ["_FULL_UPLOAD", "_WEBHOOK_UPLOAD", "_SINGLE_UPLOAD"])
def test_a_job_that_ends_well_closes_as_a_success(test_db, monkeypatch, path):
    stage = _Stage(test_db, monkeypatch)
    ends = []

    with upload_module._upload_job(stage.job_id, getattr(upload_module, path), at_end=lambda db, settled, stopped: ends.append((db, settled, stopped))) as run:
        assert run.db is test_db and run.find_job().id == stage.job_id
        run.start("Starting the upload...", progress=5)
        running = stage.job()
        assert (running.status, running.message, running.progress) == ("running", "Starting the upload...", 5)
        run.service = upload_module.AssetUploadService(run.db)

    assert stage.started == [f"{getattr(upload_module, path).section} Job {stage.job_id}"]
    assert stage.service_calls == CLEANUP
    assert ends == [(test_db, True, False)]
    assert stage.ended(success=True)
    assert stage.errors == [] and stage.sections == []


def test_cleanup_that_fails_does_not_change_how_the_job_ended(test_db, monkeypatch):
    stage = _Stage(test_db, monkeypatch, cleanup_error=RuntimeError("cache gone"))

    with upload_module._upload_job(stage.job_id, upload_module._FULL_UPLOAD) as run:
        run.find_job()
        run.service = upload_module.AssetUploadService(run.db)

    assert stage.ended(success=True) and stage.errors == []


def test_a_job_that_never_made_its_service_still_closes(test_db, monkeypatch):
    stage = _Stage(test_db, monkeypatch)

    with upload_module._upload_job(stage.job_id, upload_module._SINGLE_UPLOAD) as run:
        run.find_job()
        raise RuntimeError("no destination")

    assert stage.service_calls == [] and stage.job().status == "failed"
    assert stage.ended(success=False)


def _calls(tree, name):
    return [node for node in ast.walk(tree) if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == name]


def test_every_upload_job_runs_inside_the_shared_frame():
    """A job that opened its own log or handled its own stop would drift from the other two."""
    tree = ast.parse(inspect.getsource(upload_module))
    functions = {node.name: node for node in tree.body if isinstance(node, ast.FunctionDef)}
    paths = []
    for name in upload_module.__all__:
        *setup, frame = functions[name].body
        assert all(isinstance(statement, (ast.Assign, ast.AnnAssign)) for statement in setup), name
        assert isinstance(frame, ast.With) and len(frame.items) == 1, name
        opened = frame.items[0].context_expr
        assert isinstance(opened, ast.Call) and opened.func.id == "_upload_job" and opened.args[0].id == "job_id", name
        paths.append(opened.args[1].id)

    known = sorted(name for name, value in vars(upload_module).items() if isinstance(value, upload_module._UploadPath))
    assert sorted(paths) == known == ["_FULL_UPLOAD", "_SINGLE_UPLOAD", "_WEBHOOK_UPLOAD"]
    for name in ("add_job_log_handler", "remove_job_log_handler", "finalize_job_cancelled", "_mark_job_failed"):
        assert len(_calls(tree, name)) == 1, f"{name} belongs to _upload_job alone"
    assert len(_calls(tree, "_upload_progress")) == len(upload_module.__all__)


class _Progress:
    """A job's progress reporter with the clock and the job writes in the test's hands."""

    def __init__(self, monkeypatch, label, *, at=8, **options):
        self.now, self.written, self.checked = 100.0, [], []
        self.job = SimpleNamespace(progress=at)
        monkeypatch.setattr(upload_module, "time", SimpleNamespace(monotonic=lambda: self.now))
        monkeypatch.setattr(upload_module, "check_cancelled", self.checked.append)
        monkeypatch.setattr(upload_module, "update_job_state", lambda db, job, **said: self.written.append((db, job, said)))
        self.report = upload_module._upload_progress("db", self.job, 7, label, **options)

    def said(self):
        return [(said["progress"], said["message"]) for _db, _job, said in self.written]


def test_progress_moves_the_bar_between_its_ends_and_says_how_far(monkeypatch):
    progress = _Progress(monkeypatch, "Manual single upload", start=35, end=95, about="movie: Alien")

    progress.report(1, 4, {"matched": 1, "uploaded": 1, "would_upload": 9}, "Artwork 1/4: logo.png")
    progress.report(4, 4, {"matched": 3, "uploaded": 2, "skipped": 1, "errors": 1}, "")

    assert progress.said() == [
        (50, "Manual single upload: 1/4 processed for movie: Alien | matched=1, uploaded=1, skipped=0, errors=0"),
        (95, "Manual single upload: 4/4 processed for movie: Alien | matched=3, uploaded=2, skipped=1, errors=1"),
    ]
    assert progress.written[0][:2] == ("db", progress.job) and progress.checked == [7, 7]


def test_progress_of_a_dry_run_counts_what_would_go_up(monkeypatch):
    progress = _Progress(monkeypatch, "Asset upload dry run", start=10, end=95, dry_run=True)

    progress.report(1, 2, {"matched": 2, "uploaded": 9, "would_upload": 2}, "")

    assert progress.said() == [(52, "Asset upload dry run: 1/2 processed | matched=2, would_upload=2, skipped=0, errors=0")]


def test_progress_is_written_only_when_the_bar_moves_or_the_count_is_full(monkeypatch):
    progress = _Progress(monkeypatch, "Webhook upload", start=45, end=90)

    for processed in (1, 2, 3, 30, 30, 1000, 1000):
        progress.now += 60
        progress.report(processed, 1000, {}, "")

    assert [bar for bar, _message in progress.said()] == [45, 46, 90, 90]


def test_a_bar_never_goes_back(monkeypatch):
    progress = _Progress(monkeypatch, "Webhook upload", at=70, start=45, end=90)

    progress.report(1, 2, {}, "")
    progress.report(3, 4, {}, "")
    progress.report(4, 4, {}, "")

    assert [bar for bar, _message in progress.said()] == [78, 90]


def test_a_full_run_shows_the_service_line_and_writes_at_least_every_so_often(monkeypatch):
    progress = _Progress(monkeypatch, "Asset upload", at=5, start=10, end=95, relay=True)

    for seconds, message in ((0, "Overlays: reading file details"), (0.5, "second"), (0.7, "third"), (0.1, "fourth"), (1.25, "")):
        progress.now += seconds
        progress.report(0, 1000, {}, message)

    assert progress.said() == [
        (10, "Overlays: reading file details"),
        (10, "fourth"),
        (10, "Asset upload: 0/1000 processed | matched=0, uploaded=0, skipped=0, errors=0"),
    ]


def test_a_stop_request_is_noticed_at_a_progress_report(monkeypatch):
    progress = _Progress(monkeypatch, "Asset upload", start=10, end=95)

    def stop(_job_id):
        raise JobCancelled()

    monkeypatch.setattr(upload_module, "check_cancelled", stop)
    with pytest.raises(JobCancelled):
        progress.report(5, 10, {}, "")

    assert progress.written == []
