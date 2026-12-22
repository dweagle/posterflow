"""
Tests for the post-job scripts feature:
  - GET  /api/scripts/available
  - GET  /api/scripts/hooks
  - PUT  /api/scripts/hooks
  - core/hooks.py  run_post_job_hook()
"""
import json
import subprocess
from pathlib import Path
from typing import get_args
from unittest.mock import MagicMock, patch


from api.scripts import HookConfig
from models.setting import Setting, get_setting_value
from core.hooks import (
    HOOK_KEY_LABELS,
    HOOK_KEY_SYNC_ONE,
    HOOK_KEY_WORKFLOW,
    HOOK_KEYS,
    RUN_WHEN,
    TRIGGER_ON,
    _validate_script,
    run_post_job_hook,
)


# ---------------------------------------------------------------------------
# API – GET /api/scripts/available
# ---------------------------------------------------------------------------

def test_available_scripts_empty(client, tmp_path, monkeypatch):
    """Returns an empty list when the scripts dir has no files."""
    monkeypatch.setattr("core.hooks.SCRIPTS_DIR", tmp_path)
    monkeypatch.setattr("api.scripts.SCRIPTS_DIR", tmp_path)

    response = client.get("/api/scripts/available")
    assert response.status_code == 200
    assert response.json()["scripts"] == []


def test_available_scripts_lists_files(client, tmp_path, monkeypatch):
    """Returns only executable filenames found in the scripts directory."""
    s1 = tmp_path / "notify.sh"
    s1.write_text("#!/bin/bash\necho hi")
    s1.chmod(0o755)
    s2 = tmp_path / "cleanup.sh"
    s2.write_text("#!/bin/bash\necho bye")
    s2.chmod(0o755)

    monkeypatch.setattr("core.hooks.SCRIPTS_DIR", tmp_path)
    monkeypatch.setattr("api.scripts.SCRIPTS_DIR", tmp_path)

    response = client.get("/api/scripts/available")
    assert response.status_code == 200
    scripts = response.json()["scripts"]
    assert sorted(scripts) == ["cleanup.sh", "notify.sh"]


def test_available_scripts_ignores_subdirectories(client, tmp_path, monkeypatch):
    """Subdirectories inside the scripts dir are not listed."""
    s = tmp_path / "script.sh"
    s.write_text("#!/bin/bash")
    s.chmod(0o755)
    (tmp_path / "subdir").mkdir()

    monkeypatch.setattr("core.hooks.SCRIPTS_DIR", tmp_path)
    monkeypatch.setattr("api.scripts.SCRIPTS_DIR", tmp_path)

    response = client.get("/api/scripts/available")
    assert response.status_code == 200
    assert response.json()["scripts"] == ["script.sh"]


def test_available_scripts_excludes_non_executable(client, tmp_path, monkeypatch):
    """Non-executable files (e.g. .log files) are not listed."""
    exe = tmp_path / "hook.sh"
    exe.write_text("#!/bin/bash\necho hi")
    exe.chmod(0o755)
    log = tmp_path / "hook.log"
    log.write_text("some log output")
    log.chmod(0o644)  # not executable

    monkeypatch.setattr("core.hooks.SCRIPTS_DIR", tmp_path)
    monkeypatch.setattr("api.scripts.SCRIPTS_DIR", tmp_path)

    response = client.get("/api/scripts/available")
    assert response.status_code == 200
    assert response.json()["scripts"] == ["hook.sh"]


# ---------------------------------------------------------------------------
# API – GET /api/scripts/hooks
# ---------------------------------------------------------------------------

def test_get_hooks_returns_defaults_when_no_setting(client, test_db):
    """All hooks are returned with enabled=False when nothing is configured."""
    response = client.get("/api/scripts/hooks")
    assert response.status_code == 200
    hooks = response.json()["hooks"]

    for key in ["sync_one", "sync_all", "workflow", "asset_renamer", "border_replacer", "unmatched_assets"]:
        assert key in hooks
        assert hooks[key]["enabled"] is False
        assert hooks[key]["run_when"] == "always"
        assert hooks[key]["trigger_on"] == "always"


def test_get_hooks_merges_stored_config(client, test_db):
    """Hooks endpoint merges stored config with defaults."""
    stored = {
        "sync_one": {"enabled": True, "script": "notify.sh", "run_when": "scheduled", "trigger_on": "success"},
    }
    test_db.add(Setting(key="post_job_hooks", value=json.dumps(stored)))
    test_db.commit()

    response = client.get("/api/scripts/hooks")
    assert response.status_code == 200
    hooks = response.json()["hooks"]

    assert hooks["sync_one"]["enabled"] is True
    assert hooks["sync_one"]["script"] == "notify.sh"
    assert hooks["sync_one"]["run_when"] == "scheduled"
    # Keys not in stored config still have defaults
    assert hooks["sync_all"]["enabled"] is False


# ---------------------------------------------------------------------------
# API – PUT /api/scripts/hooks
# ---------------------------------------------------------------------------

def test_save_hooks_persists_to_db(client, test_db):
    """Saving hooks writes the config to the post_job_hooks setting."""
    payload = {
        "hooks": {
            "sync_one": {"enabled": True, "script": "test.sh", "run_when": "always", "trigger_on": "success"},
            "sync_all": {"enabled": False, "script": "", "run_when": "always", "trigger_on": "always"},
            "workflow": {"enabled": False, "script": "", "run_when": "always", "trigger_on": "always"},
            "asset_renamer": {"enabled": False, "script": "", "run_when": "always", "trigger_on": "always"},
            "border_replacer": {"enabled": False, "script": "", "run_when": "always", "trigger_on": "always"},
            "unmatched_assets": {"enabled": False, "script": "", "run_when": "always", "trigger_on": "always"},
        }
    }

    response = client.put("/api/scripts/hooks", json=payload)
    assert response.status_code == 200

    saved = test_db.query(Setting).filter(Setting.key == "post_job_hooks").first()
    assert saved is not None
    data = json.loads(saved.value)
    assert data["sync_one"]["enabled"] is True
    assert data["sync_one"]["script"] == "test.sh"
    assert data["sync_one"]["trigger_on"] == "success"


def test_save_hooks_rejects_unknown_key(client, test_db):
    """Unknown hook keys are rejected with 400."""
    payload = {
        "hooks": {
            "totally_made_up": {"enabled": True, "script": "x.sh", "run_when": "always", "trigger_on": "always"},
        }
    }
    response = client.put("/api/scripts/hooks", json=payload)
    assert response.status_code == 400


def test_save_hooks_rejects_invalid_run_when(client, test_db):
    """A run_when value outside the list is refused."""
    payload = {
        "hooks": {
            "sync_one": {"enabled": True, "script": "x.sh", "run_when": "whenever", "trigger_on": "always"},
        }
    }
    response = client.put("/api/scripts/hooks", json=payload)
    assert response.status_code == 422


def test_save_hooks_rejects_invalid_trigger_on(client, test_db):
    """A trigger_on value outside the list is refused."""
    payload = {
        "hooks": {
            "sync_one": {"enabled": True, "script": "x.sh", "run_when": "always", "trigger_on": "sometimes"},
        }
    }
    response = client.put("/api/scripts/hooks", json=payload)
    assert response.status_code == 422


# ---------------------------------------------------------------------------
# API – the answers, field for field
# ---------------------------------------------------------------------------

UNSET_HOOK = {"enabled": False, "script": "", "run_when": "always", "trigger_on": "always"}


def test_the_script_routes_answer_with_these_fields_and_no_others(client, test_db, tmp_path, monkeypatch):
    script = tmp_path / "notify.sh"
    script.write_text("#!/bin/bash\necho hi")
    script.chmod(0o755)
    monkeypatch.setattr("core.hooks.SCRIPTS_DIR", tmp_path)
    monkeypatch.setattr("api.scripts.SCRIPTS_DIR", tmp_path)

    assert client.get("/api/scripts/available").json() == {"scripts": ["notify.sh"], "scripts_dir": str(tmp_path)}

    unset = client.get("/api/scripts/hooks").json()
    assert unset == {
        "hooks": {key: {**UNSET_HOOK, "label": label} for key, label in HOOK_KEY_LABELS.items()},
        "scripts_dir": str(tmp_path),
    }
    # The page shows one row per hook in the order they are sent
    assert list(unset["hooks"]) == HOOK_KEYS

    saved_hooks = {
        "sync_one": {"enabled": True, "script": "notify.sh", "run_when": "scheduled", "trigger_on": "failure"},
        "workflow": UNSET_HOOK,
    }
    sent = {"sync_one": {**saved_hooks["sync_one"], "script": "  notify.sh "}, "workflow": {}}
    saved = client.put("/api/scripts/hooks", json={"hooks": sent})
    assert saved.status_code == 200
    assert saved.json() == {"message": "Hooks saved", "hooks": saved_hooks}
    assert json.loads(test_db.query(Setting).filter(Setting.key == "post_job_hooks").one().value) == saved_hooks

    after = client.get("/api/scripts/hooks").json()
    assert after["hooks"]["sync_one"] == {**saved_hooks["sync_one"], "label": HOOK_KEY_LABELS["sync_one"]}
    assert after["hooks"]["sync_all"] == {**UNSET_HOOK, "label": HOOK_KEY_LABELS["sync_all"]}
    assert list(after["hooks"]) == HOOK_KEYS


def test_a_refused_hook_says_why(client, test_db):
    def refusal(key: str, **changed) -> dict:
        return client.put("/api/scripts/hooks", json={"hooks": {key: {**UNSET_HOOK, **changed}}}).json()

    def not_a_choice(field: str, value: str) -> tuple[list, str]:
        (error,) = refusal("sync_one", **{field: value})["detail"]
        return error["loc"], error["msg"]

    assert refusal("made_up") == {"detail": "Unknown hook key: 'made_up'"}
    assert not_a_choice("run_when", "whenever") == (
        ["body", "hooks", "sync_one", "run_when"], "Input should be 'always', 'scheduled' or 'manual'")
    assert not_a_choice("trigger_on", "sometimes") == (
        ["body", "hooks", "sync_one", "trigger_on"], "Input should be 'always', 'success' or 'failure'")
    assert test_db.query(Setting).filter(Setting.key == "post_job_hooks").first() is None


def test_saved_hooks_that_cannot_be_read_count_as_unset(client, test_db):
    test_db.add(Setting(key="post_job_hooks", value="not json"))
    test_db.commit()
    hooks = client.get("/api/scripts/hooks").json()["hooks"]
    assert hooks == {key: {**UNSET_HOOK, "label": label} for key, label in HOOK_KEY_LABELS.items()}


def test_script_output_logging_is_read_and_switched_with_these_fields_and_no_others(client, test_db):
    def saved() -> str | None:
        return get_setting_value(test_db, "hooks_script_logging")

    assert client.get("/api/scripts/logging").json() == {"enabled": True}
    assert saved() is None

    switched = client.put("/api/scripts/logging", json={"enabled": False})
    assert switched.status_code == 200
    assert switched.json() == {"enabled": False}
    assert saved() == "false"
    assert client.get("/api/scripts/logging").json() == {"enabled": False}

    assert client.put("/api/scripts/logging", json={"enabled": True}).json() == {"enabled": True}
    assert saved() == "true"


# ---------------------------------------------------------------------------
# What a hook can be set to is listed once
# ---------------------------------------------------------------------------

SCRIPTS_PAGE = Path(__file__).resolve().parents[2] / "frontend/src/components/settings/SettingsScriptsSection.tsx"

# Whether a hook runs, by how its job was started and by whether the job succeeded
RUNS_WHEN_STARTED = {
    "always": {"manual": True, "scheduled": True},
    "scheduled": {"manual": False, "scheduled": True},
    "manual": {"manual": True, "scheduled": False},
}
RUNS_WHEN_ENDED = {
    "always": {True: True, False: True},
    "success": {True: True, False: False},
    "failure": {True: False, False: True},
}


def test_a_hook_takes_the_choices_the_runner_lists():
    assert get_args(HookConfig.model_fields["run_when"].annotation) == RUN_WHEN
    assert get_args(HookConfig.model_fields["trigger_on"].annotation) == TRIGGER_ON


def test_the_scripts_page_words_every_choice_the_backend_takes():
    page = SCRIPTS_PAGE.read_text()
    assert "Record<HookConfig['run_when'], string>" in page
    assert "Record<HookConfig['trigger_on'], string>" in page
    assert "<option value=\"" not in page.replace('<option value="">', "")


def test_every_choice_has_its_rule_in_the_runner(tmp_path, monkeypatch):
    assert tuple(RUNS_WHEN_STARTED) == RUN_WHEN
    assert tuple(RUNS_WHEN_ENDED) == TRIGGER_ON
    _make_executable_script(tmp_path, "test.sh")
    monkeypatch.setattr("core.hooks.SCRIPTS_DIR", tmp_path)

    def runs(run_when: str, trigger_on: str, triggered_by: str, success: bool) -> bool:
        hooks = {HOOK_KEY_SYNC_ONE: {"enabled": True, "script": "test.sh", "run_when": run_when, "trigger_on": trigger_on}}
        finished = MagicMock(returncode=0, stdout="", stderr="")
        with patch("models.setting.get_setting_value", return_value=json.dumps(hooks)), \
             patch("subprocess.run", return_value=finished) as mock_run:
            run_post_job_hook(HOOK_KEY_SYNC_ONE, success=success, triggered_by=triggered_by, db=MagicMock())
        return mock_run.called

    for run_when, by_start in RUNS_WHEN_STARTED.items():
        for triggered_by, expected in by_start.items():
            assert runs(run_when, "always", triggered_by, True) is expected, (run_when, triggered_by)
    for trigger_on, by_end in RUNS_WHEN_ENDED.items():
        for success, expected in by_end.items():
            assert runs("always", trigger_on, "manual", success) is expected, (trigger_on, success)


# ---------------------------------------------------------------------------
# core/hooks.py – _validate_script
# ---------------------------------------------------------------------------

def test_validate_script_rejects_path_traversal(tmp_path, monkeypatch):
    monkeypatch.setattr("core.hooks.SCRIPTS_DIR", tmp_path)
    valid, err = _validate_script("../../etc/passwd")
    assert not valid
    assert "path separators" in err.lower() or "invalid" in err.lower()


def test_validate_script_rejects_subdirectory_separator(tmp_path, monkeypatch):
    monkeypatch.setattr("core.hooks.SCRIPTS_DIR", tmp_path)
    valid, err = _validate_script("subdir/script.sh")
    assert not valid


def test_validate_script_rejects_missing_file(tmp_path, monkeypatch):
    monkeypatch.setattr("core.hooks.SCRIPTS_DIR", tmp_path)
    valid, err = _validate_script("ghost.sh")
    assert not valid
    assert "not found" in err.lower()


def test_validate_script_rejects_non_executable(tmp_path, monkeypatch):
    monkeypatch.setattr("core.hooks.SCRIPTS_DIR", tmp_path)
    script = tmp_path / "nope.sh"
    script.write_text("#!/bin/bash")
    script.chmod(0o644)  # not executable

    valid, err = _validate_script("nope.sh")
    assert not valid
    assert "executable" in err.lower()


def test_validate_script_accepts_valid_executable(tmp_path, monkeypatch):
    monkeypatch.setattr("core.hooks.SCRIPTS_DIR", tmp_path)
    script = tmp_path / "ok.sh"
    script.write_text("#!/bin/bash\necho hi")
    script.chmod(0o755)

    valid, err = _validate_script("ok.sh")
    assert valid
    assert err == ""


# ---------------------------------------------------------------------------
# core/hooks.py – run_post_job_hook (execution logic)
# ---------------------------------------------------------------------------

def _make_executable_script(tmp_path: Path, name: str = "test.sh") -> Path:
    script = tmp_path / name
    script.write_text("#!/bin/bash\necho 'hook ran'")
    script.chmod(0o755)
    return script


def test_hook_skips_when_disabled(tmp_path, monkeypatch):
    """Hook with enabled=False is never executed."""
    _make_executable_script(tmp_path, "test.sh")
    monkeypatch.setattr("core.hooks.SCRIPTS_DIR", tmp_path)

    hooks = {HOOK_KEY_SYNC_ONE: {"enabled": False, "script": "test.sh", "run_when": "always", "trigger_on": "always"}}
    db = MagicMock()

    with patch("models.setting.get_setting_value", return_value=json.dumps(hooks)), \
         patch("subprocess.run") as mock_run:
        run_post_job_hook(HOOK_KEY_SYNC_ONE, success=True, triggered_by="manual", db=db)
        mock_run.assert_not_called()


def test_hook_skips_when_run_when_scheduled_but_triggered_manually(tmp_path, monkeypatch):
    monkeypatch.setattr("core.hooks.SCRIPTS_DIR", tmp_path)
    _make_executable_script(tmp_path, "test.sh")

    hooks = {HOOK_KEY_SYNC_ONE: {"enabled": True, "script": "test.sh", "run_when": "scheduled", "trigger_on": "always"}}
    db = MagicMock()

    with patch("models.setting.get_setting_value", return_value=json.dumps(hooks)), \
         patch("subprocess.run") as mock_run:
        run_post_job_hook(HOOK_KEY_SYNC_ONE, success=True, triggered_by="manual", db=db)
        mock_run.assert_not_called()


def test_hook_skips_when_trigger_on_success_but_job_failed(tmp_path, monkeypatch):
    monkeypatch.setattr("core.hooks.SCRIPTS_DIR", tmp_path)
    _make_executable_script(tmp_path, "test.sh")

    hooks = {HOOK_KEY_SYNC_ONE: {"enabled": True, "script": "test.sh", "run_when": "always", "trigger_on": "success"}}
    db = MagicMock()

    with patch("models.setting.get_setting_value", return_value=json.dumps(hooks)), \
         patch("subprocess.run") as mock_run:
        run_post_job_hook(HOOK_KEY_SYNC_ONE, success=False, triggered_by="manual", db=db)
        mock_run.assert_not_called()


def test_hook_executes_when_all_conditions_met(tmp_path, monkeypatch):
    monkeypatch.setattr("core.hooks.SCRIPTS_DIR", tmp_path)
    _make_executable_script(tmp_path, "test.sh")

    hooks = {HOOK_KEY_SYNC_ONE: {"enabled": True, "script": "test.sh", "run_when": "always", "trigger_on": "always"}}
    db = MagicMock()

    mock_result = MagicMock()
    mock_result.returncode = 0
    mock_result.stdout = ""
    mock_result.stderr = ""

    with patch("models.setting.get_setting_value", return_value=json.dumps(hooks)), \
         patch("subprocess.run", return_value=mock_result) as mock_run:
        run_post_job_hook(HOOK_KEY_SYNC_ONE, success=True, triggered_by="manual", db=db)
        mock_run.assert_called_once()

        call_args = mock_run.call_args
        # Must NOT use shell=True
        assert call_args.kwargs.get("shell") is not True
        # Env vars are passed
        env = call_args.kwargs["env"]
        assert env["POSTERFLOW_JOB"] == HOOK_KEY_SYNC_ONE
        assert env["POSTERFLOW_STATUS"] == "success"
        assert env["POSTERFLOW_TRIGGERED_BY"] == "manual"


def test_hook_passes_failure_status_in_env(tmp_path, monkeypatch):
    monkeypatch.setattr("core.hooks.SCRIPTS_DIR", tmp_path)
    _make_executable_script(tmp_path, "test.sh")

    hooks = {HOOK_KEY_WORKFLOW: {"enabled": True, "script": "test.sh", "run_when": "always", "trigger_on": "failure"}}
    db = MagicMock()

    mock_result = MagicMock()
    mock_result.returncode = 0
    mock_result.stdout = ""
    mock_result.stderr = ""

    with patch("models.setting.get_setting_value", return_value=json.dumps(hooks)), \
         patch("subprocess.run", return_value=mock_result) as mock_run:
        run_post_job_hook(HOOK_KEY_WORKFLOW, success=False, triggered_by="scheduled", db=db)
        mock_run.assert_called_once()
        env = mock_run.call_args.kwargs["env"]
        assert env["POSTERFLOW_STATUS"] == "failure"
        assert env["POSTERFLOW_TRIGGERED_BY"] == "scheduled"


def test_hook_does_not_raise_on_timeout(tmp_path, monkeypatch):
    """A timed-out hook must not propagate an exception."""
    monkeypatch.setattr("core.hooks.SCRIPTS_DIR", tmp_path)
    _make_executable_script(tmp_path, "slow.sh")

    hooks = {HOOK_KEY_SYNC_ONE: {"enabled": True, "script": "slow.sh", "run_when": "always", "trigger_on": "always"}}
    db = MagicMock()

    with patch("models.setting.get_setting_value", return_value=json.dumps(hooks)), \
         patch("subprocess.run", side_effect=subprocess.TimeoutExpired(cmd="slow.sh", timeout=60)):
        # Must not raise
        run_post_job_hook(HOOK_KEY_SYNC_ONE, success=True, triggered_by="manual", db=db)


def test_hook_does_not_raise_on_unexpected_error(tmp_path, monkeypatch):
    """Any unexpected exception inside the hook runner must be swallowed."""
    monkeypatch.setattr("core.hooks.SCRIPTS_DIR", tmp_path)
    _make_executable_script(tmp_path, "boom.sh")

    hooks = {HOOK_KEY_SYNC_ONE: {"enabled": True, "script": "boom.sh", "run_when": "always", "trigger_on": "always"}}
    db = MagicMock()

    with patch("models.setting.get_setting_value", return_value=json.dumps(hooks)), \
         patch("subprocess.run", side_effect=RuntimeError("unexpected")):
        run_post_job_hook(HOOK_KEY_SYNC_ONE, success=True, triggered_by="manual", db=db)


def test_hook_skips_when_triggered_by_workflow(tmp_path, monkeypatch):
    """Sub-module hooks are suppressed when triggered as part of a workflow run."""
    monkeypatch.setattr("core.hooks.SCRIPTS_DIR", tmp_path)
    _make_executable_script(tmp_path, "test.sh")

    hooks = {HOOK_KEY_SYNC_ONE: {"enabled": True, "script": "test.sh", "run_when": "always", "trigger_on": "always"}}
    db = MagicMock()

    with patch("models.setting.get_setting_value", return_value=json.dumps(hooks)), \
         patch("subprocess.run") as mock_run:
        run_post_job_hook(HOOK_KEY_SYNC_ONE, success=True, triggered_by="workflow", db=db)
        mock_run.assert_not_called()


def test_hook_settings_that_cannot_be_read_run_nothing_and_say_so_as_a_warning():
    with patch("models.setting.get_setting_value", return_value="{not json"), \
         patch("subprocess.run") as mock_run, \
         patch("core.hooks.log_warning") as warned, \
         patch("core.hooks.log_error") as failed:
        run_post_job_hook(HOOK_KEY_SYNC_ONE, success=True, triggered_by="manual", db=MagicMock())

    assert not mock_run.called
    assert warned.called and not failed.called
