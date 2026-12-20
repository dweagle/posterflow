"""A job goes by a saved name, a schedule name, a log name, a notification name and a script hook name. These fail when one copy drifts from the jobs table, or a job status is written out apart from its list."""

import ast
import functools
import re
from pathlib import Path
from typing import get_args

from api.job_logs import PRIMARY_JOB_TYPES, JobLogs
from api.jobs import JobSchema
from api.schedules import VALID_JOB_TYPES
from core import hooks
from core.job_table import HOOK_LABELS, JOBS, LOG_TYPES, NOTIFICATION_FEATURES, SCHEDULE_TYPES, SYNC_SCHEDULE
from core.logging import JOB_LOG_LINE_TAGS, JOB_LOG_TAGS
from models import job as job_model
from models.job import JOB_STATUSES, JOB_STATUSES_ACTIVE, JOB_STATUSES_RECENT_TERMINAL
from services.discord_notifications import DISCORD_NOTIFICATION_FEATURES

BACKEND = Path(__file__).resolve().parent.parent
FRONTEND = BACKEND.parent / "frontend" / "src"

SAVED_JOB_TYPES = {name: value for name, value in vars(job_model).items() if name.startswith("JOB_TYPE_")}
HOOK_KEYS = {name: value for name, value in vars(hooks).items() if name.startswith("HOOK_KEY_") and isinstance(value, str)}
EVERY_NAME = {*SCHEDULE_TYPES, *LOG_TYPES, *NOTIFICATION_FEATURES, *HOOK_LABELS}
# Sync is the one job whose lists use different names
SYNC_NAMES = {SYNC_SCHEDULE, "artwork_sync", "sync_one", "sync_all", "sync"}

# Names the jobs and pages went by before. The older webhook addresses, the redirects from the older
# page addresses and Plex's own uploads folder keep theirs.
OLD_JOB_WORDS = re.compile(
    r"[Pp]oster[_ -][Rr]enamer|POSTER_RENAMER|PosterRename|poster_rename_for_schedule"
    r"|(?<!path=\")[Pp]oster[_ -]?[Mm]anager|POSTER_MANAGER"
    r"|plex_upload(?!s)|PLEX_UPLOAD(?!S)|(?<!path=\")plex-upload(?!/webhook(?![-\w]))|PlexUpload|plexUpload|Plex Upload(?!s)"
    r"|poster_workflow|Poster Workflow|[Pp]osterWorkflow"
)
# The upgrade tests write the old names on purpose
OLD_WORDS_ALLOWED_IN = {"test_migrations.py", "test_job_table.py"}
# The older webhook address is written only where it is served and where that is tested
OLD_WEBHOOK_ADDRESS = "plex-upload/webhook"
OLD_WEBHOOK_ADDRESS_ALLOWED_IN = {"backend/api/asset_upload.py", "backend/core/auth.py", "backend/tests/test_asset_upload_api.py", "backend/tests/test_auth.py"}

MASTER = "core/job_table.py"
# Lists and maps in backend code that name three or more jobs by hand. A new one should read the table.
KNOWN_JOB_LISTS = {
    # the log tags of each job log, kept beside the tags themselves
    "core/logging.py": 2,
    # workflow steps, which are not jobs
    "models/workflow.py": 1,
    "modules/flow.py": 1,
}

STATUS_MASTER = "utils/jobStatuses.ts"
# The types written from the backend's models, its status list among them
GENERATED_TYPES = "api/generated/"
STATUS_CONSTANTS = {name: value for name, value in vars(job_model).items() if name.startswith("JOB_STATUS_")}
# Backend lines that quote a word a job status also uses, for a status that is not a job's
KNOWN_QUOTED_STATUSES = {
    # the app's own state at the root address
    "main.py": 1,
    # the status of a command sent to Sonarr or Radarr
    "services/arr_renamer.py": 1,
    "services/arr_upgrader.py": 3,
    # a file still waiting on its match
    "services/idarr_runner.py": 2,
}
# Frontend lines that name two job statuses in quotes
KNOWN_FRONTEND_STATUS_LINES = {
    # a CSS class named "running", beside the pending status
    "pages/Dashboard.tsx": 1,
}


@functools.cache
def _backend_trees() -> tuple[tuple[str, ast.Module], ...]:
    found = []
    for path in sorted(BACKEND.rglob("*.py")):
        relative = path.relative_to(BACKEND)
        if relative.parts[0] not in ("tests", "alembic"):
            found.append((relative.as_posix(), ast.parse(path.read_text())))
    return tuple(found)


def _text(node: ast.AST | None) -> str | None:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _calls(function: str) -> list[ast.Call]:
    """Every call of a function by its bare name in backend code."""
    return [
        node for _, tree in _backend_trees() for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == function
    ]


def _frontend(path: str, pattern: str, each: str) -> set[str]:
    match = re.search(pattern, (FRONTEND / path).read_text(), re.S)
    assert match, f"{pattern!r} not found in frontend/src/{path}"
    return set(re.findall(each, match.group(1), re.M))


def _frontend_keys(path: str, name: str) -> set[str]:
    """The keys of a map written out in a frontend file."""
    return _frontend(path, rf"const {name}\b[^=]*= \{{\n(.*?)\n\}}", r"^  '?([\w ]+?)'?: ")


def _frontend_labels(path: str, name: str) -> dict[str, str]:
    """A map of names to labels written out in a frontend file."""
    match = re.search(rf"const {name}\b[^=]*= \{{\n(.*?)\n\}}", (FRONTEND / path).read_text(), re.S)
    assert match, f"{name} not found in frontend/src/{path}"
    return dict(re.findall(r"^  (\w+): '([^']*)',$", match.group(1), re.M))


def _quoted_statuses() -> dict[str, int]:
    """How often each backend file sets a status to a quoted job status word, or tests one against it."""

    def status(node: ast.AST) -> bool:
        return (isinstance(node, ast.Name) and node.id == "status") or (isinstance(node, ast.Attribute) and node.attr == "status")

    def quoted(node: ast.AST | None) -> bool:
        members = node.elts if isinstance(node, (ast.Tuple, ast.List, ast.Set)) else [node]
        return any(_text(member) in JOB_STATUSES for member in members)

    found: dict[str, int] = {}
    for path, tree in _backend_trees():
        for node in ast.walk(tree):
            if (
                (isinstance(node, ast.keyword) and node.arg == "status" and quoted(node.value))
                or (isinstance(node, ast.Compare) and status(node.left) and any(quoted(other) for other in node.comparators))
                or (isinstance(node, ast.Assign) and any(status(target) for target in node.targets) and quoted(node.value))
                or (isinstance(node, ast.Dict) and any(_text(key) == "status" and quoted(value) for key, value in zip(node.keys, node.values)))
            ):
                found[path] = found.get(path, 0) + 1
    return found


def _frontend_status_list(name: str) -> list[str]:
    match = re.search(rf"export const {name} = \[(.*?)\] as const", (FRONTEND / STATUS_MASTER).read_text())
    assert match, f"{name} not found in frontend/src/{STATUS_MASTER}"
    return re.findall(r"'(\w+)'", match.group(1))


def _frontend_status_lines() -> dict[str, int]:
    """How many lines of each frontend file name two job statuses in quotes. Comments are left out."""
    quoted = re.compile(r"""['"`](%s)['"`]""" % "|".join(JOB_STATUSES))
    found: dict[str, int] = {}
    for path in sorted(FRONTEND.rglob("*.ts*")):
        relative = path.relative_to(FRONTEND).as_posix()
        if relative == STATUS_MASTER or relative.startswith(GENERATED_TYPES):
            continue
        code = (re.split(r"(?:^|\s)//", line, maxsplit=1)[0] for line in path.read_text().splitlines())
        lines = sum(1 for line in code if len(set(quoted.findall(line))) >= 2)
        if lines:
            found[relative] = lines
    return found


def test_the_old_job_words_stay_gone():
    found = []
    sources = [path for path in BACKEND.rglob("*.py") if "alembic/versions" not in path.as_posix() and path.name not in OLD_WORDS_ALLOWED_IN]
    sources += [path for path in FRONTEND.parent.rglob("*") if path.suffix in (".ts", ".tsx", ".css") and "node_modules" not in path.parts and "dist" not in path.parts]
    for path in sources:
        name = path.relative_to(BACKEND.parent).as_posix()
        for number, line in enumerate(path.read_text().splitlines(), 1):
            if OLD_JOB_WORDS.search(line) or (OLD_WEBHOOK_ADDRESS in line and name not in OLD_WEBHOOK_ADDRESS_ALLOWED_IN):
                found.append(f"{name}:{number}")
    assert found == []


def test_every_saved_job_type_is_in_one_row():
    rows = [name for job in JOBS for name in job.saved_as]
    assert sorted(rows) == sorted(SAVED_JOB_TYPES.values())


def test_a_job_goes_by_one_name():
    for job in JOBS:
        names = {job.schedule, job.log, job.notification, job.hook} - {None}
        if names & SYNC_NAMES:
            assert names <= SYNC_NAMES
            continue
        assert len(names) <= 1, f"{job.name} goes by {sorted(names)}"
        assert all(saved.startswith(name) for saved in job.saved_as for name in names), f"a run of {job.name} is saved as {job.saved_as}"


def test_the_backend_lists_are_the_tables():
    assert VALID_JOB_TYPES == set(SCHEDULE_TYPES)
    assert PRIMARY_JOB_TYPES == list(LOG_TYPES)
    assert set(DISCORD_NOTIFICATION_FEATURES) == set(NOTIFICATION_FEATURES)
    assert hooks.HOOK_KEYS == list(HOOK_LABELS)
    assert hooks.HOOK_KEY_LABELS == HOOK_LABELS


def test_script_hook_names_are_the_tables():
    assert set(HOOK_KEYS.values()) == set(HOOK_LABELS)


def test_every_script_hook_is_run_by_a_job():
    run = {HOOK_KEYS.get(call.args[0].id) for call in _calls("run_post_job_hook") if call.args and isinstance(call.args[0], ast.Name)}
    assert run == set(HOOK_LABELS)


def test_every_job_log_is_written_by_a_job():
    written = {_text(call.args[0]) for call in _calls("add_job_log_handler") if call.args}
    assert written == set(LOG_TYPES)


def test_every_job_log_has_its_log_tags():
    assert set(JOB_LOG_TAGS) == set(LOG_TYPES)
    assert set(JOB_LOG_LINE_TAGS) == set(LOG_TYPES)


def test_the_scheduler_runs_every_schedule_type():
    tree = dict(_backend_trees())["core/scheduler.py"]
    handled = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Compare) and isinstance(node.left, ast.Attribute) and node.left.attr == "job_type":
            for comparator in node.comparators:
                members = comparator.elts if isinstance(comparator, (ast.List, ast.Tuple, ast.Set)) else [comparator]
                handled.update(filter(None, map(_text, members)))
    assert handled == set(SCHEDULE_TYPES)


def test_every_notification_choice_is_sent():
    sent = set()
    for _, tree in _backend_trees():
        for node in ast.walk(tree):
            if isinstance(node, ast.keyword) and node.arg == "feature_key":
                sent.add(_text(node.value))
            elif isinstance(node, ast.Assign) and any(isinstance(target, ast.Name) and target.id == "NOTIFY_FEATURE" for target in node.targets):
                sent.add(_text(node.value))
    assert sent - {None} == set(NOTIFICATION_FEATURES)


def test_a_list_of_jobs_is_a_known_one():
    found: dict[str, int] = {}
    for path, tree in _backend_trees():
        for node in ast.walk(tree):
            members = node.keys if isinstance(node, ast.Dict) else node.elts if isinstance(node, (ast.Tuple, ast.List, ast.Set)) else []
            if path != MASTER and len({_text(member) for member in members} & EVERY_NAME) >= 3:
                found[path] = found.get(path, 0) + 1
    assert found == KNOWN_JOB_LISTS


def test_frontend_schedule_picker_offers_every_schedule_type():
    offered = _frontend("components/settings/ScheduleEditModal.tsx", r"Scheduled Task</label>\s*<select(.*?)</select>", r'<option value="([^"]+)"')
    assert offered == set(SCHEDULE_TYPES)


def test_frontend_names_every_schedule_type_and_saved_job_type():
    labels = _frontend_labels("api/client.ts", "JOB_TYPE_LABELS")
    saved = {name for job in JOBS for name in job.saved_as}
    assert set(labels) == saved | set(SCHEDULE_TYPES)
    for job in JOBS:
        if len(job.saved_as) == 1:
            assert labels[job.saved_as[0]] == job.name


def test_frontend_settings_names_a_schedule_from_the_same_labels():
    source = (FRONTEND / "hooks/useSettingsSchedules.tsx").read_text()
    assert re.search(r"const getTaskLabel = [^\n]*formatJobType\(jobType\)", source)


def test_frontend_job_logs_are_the_backend_job_logs():
    # The list is answered with a field per log type, and the frontend's type is the one written from it
    assert tuple(JobLogs.model_fields) == LOG_TYPES
    assert "export type { JobLogFile, JobLogs }" in (FRONTEND / "api/jobs.ts").read_text()
    drawn = set(re.findall(r"toggleSection\('(\w+)'\)", (FRONTEND / "pages/Logs.tsx").read_text()))
    assert drawn == set(LOG_TYPES)


def test_frontend_notification_choices_are_the_backend_notification_choices():
    order = _frontend("pages/Settings.tsx", r"const NOTIFICATION_FEATURE_ORDER = \[(.*?)\]", r"'([^']+)'")
    assert order == set(NOTIFICATION_FEATURES)
    assert _frontend_keys("pages/Settings.tsx", "NOTIFICATION_FEATURE_EVENTS") == set(NOTIFICATION_FEATURES)
    assert _frontend_keys("pages/Settings.tsx", "NOTIFICATION_FEATURE_LABELS") == set(NOTIFICATION_FEATURES)


def test_every_job_status_is_listed_and_is_active_or_ended():
    assert sorted(JOB_STATUSES) == sorted(STATUS_CONSTANTS.values())
    assert sorted([*JOB_STATUSES_ACTIVE, *JOB_STATUSES_RECENT_TERMINAL]) == sorted(JOB_STATUSES)


def test_a_quoted_job_status_is_a_known_one():
    assert _quoted_statuses() == KNOWN_QUOTED_STATUSES


def test_frontend_job_statuses_are_the_backend_job_statuses():
    assert _frontend_status_list("JOB_STATUSES") == list(JOB_STATUSES)
    assert _frontend_status_list("ACTIVE_JOB_STATUSES") == JOB_STATUSES_ACTIVE
    assert _frontend_status_list("ENDED_JOB_STATUSES") == JOB_STATUSES_RECENT_TERMINAL


def test_frontend_jobs_take_their_status_from_the_list():
    # A job a route answers is the backend's own model; a job sent over the socket is typed in the frontend
    assert get_args(JobSchema.model_fields["status"].annotation) == JOB_STATUSES
    assert "export type Job = JobSchema\n" in (FRONTEND / "api/jobs.ts").read_text()
    assert _frontend("contexts/AppEventsContext.tsx", r"interface JobUpdate \{\n(.*?)\n\}", r"^  status: (.+)$") == {"JobStatus"}


def test_no_frontend_line_names_two_job_statuses_by_hand():
    assert _frontend_status_lines() == KNOWN_FRONTEND_STATUS_LINES
