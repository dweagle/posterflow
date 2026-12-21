import json
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session
from typing import Dict, List

from database import get_db
from models.setting import get_setting_value, upsert_setting
from core.hooks import list_available_scripts, HOOK_KEYS, HOOK_KEY_LABELS, SCRIPTS_DIR
from core.logging import LogTags, log_user_action, log_info
from util.api_models import AnswerModel

router = APIRouter(prefix="/api/scripts", tags=["scripts"])

_VALID_RUN_WHEN = {"always", "scheduled", "manual"}
_VALID_TRIGGER_ON = {"always", "success", "failure"}

SETTING_SCRIPT_LOGGING = "hooks_script_logging"


class HookConfig(AnswerModel):
    enabled: bool = False
    script: str = ""
    run_when: str = "always"
    trigger_on: str = "always"


class LabeledHook(HookConfig):
    label: str  # the job's name


class HooksPayload(BaseModel):
    hooks: Dict[str, HookConfig]


class HookSettings(BaseModel):
    hooks: Dict[str, LabeledHook]  # every hook, in the order the page lists them
    scripts_dir: str


class HooksSaved(BaseModel):
    message: str
    hooks: Dict[str, HookConfig]


class AvailableScripts(BaseModel):
    scripts: List[str]
    scripts_dir: str


class ScriptLogging(BaseModel):
    enabled: bool


@router.get("/available")
def get_available_scripts() -> AvailableScripts:
    """List files in /config/scripts/ that can be selected as hooks."""
    SCRIPTS_DIR.mkdir(parents=True, exist_ok=True)
    return AvailableScripts(scripts=list_available_scripts(), scripts_dir=str(SCRIPTS_DIR))


@router.get("/hooks")
def get_hooks(db: Session = Depends(get_db)) -> HookSettings:
    """Return current post-job hook configuration."""
    raw = get_setting_value(db, "post_job_hooks")

    # Build defaults for every key
    defaults: dict = {key: HookConfig().model_dump() for key in HOOK_KEYS}

    if raw:
        try:
            stored = json.loads(raw)
            if isinstance(stored, dict):
                for key in HOOK_KEYS:
                    if key in stored and isinstance(stored[key], dict):
                        defaults[key].update(stored[key])
        except (json.JSONDecodeError, TypeError):
            pass

    # Attach human-readable labels for the frontend
    hooks = {key: LabeledHook(**{**defaults[key], "label": HOOK_KEY_LABELS[key]}) for key in HOOK_KEYS}

    return HookSettings(hooks=hooks, scripts_dir=str(SCRIPTS_DIR))


@router.put("/hooks")
def save_hooks(payload: HooksPayload, db: Session = Depends(get_db)) -> HooksSaved:
    """Persist post-job hook configuration."""
    validated: dict = {}

    for key, config in payload.hooks.items():
        if key not in HOOK_KEYS:
            raise HTTPException(status_code=400, detail=f"Unknown hook key: '{key}'")

        if config.run_when not in _VALID_RUN_WHEN:
            raise HTTPException(status_code=400, detail=f"Invalid run_when '{config.run_when}' for key '{key}'")

        if config.trigger_on not in _VALID_TRIGGER_ON:
            raise HTTPException(status_code=400, detail=f"Invalid trigger_on '{config.trigger_on}' for key '{key}'")

        validated[key] = {
            "enabled": bool(config.enabled),
            "script": str(config.script or "").strip(),
            "run_when": config.run_when,
            "trigger_on": config.trigger_on,
        }

    upsert_setting(db, "post_job_hooks", json.dumps(validated))
    db.commit()

    log_user_action("Updated post-job hooks configuration", hook_count=len(validated))
    log_info(LogTags.API, f"Saved {len(validated)} hook(s)")

    return HooksSaved(message="Hooks saved", hooks=validated)


@router.get("/logging")
def get_script_logging(db: Session = Depends(get_db)) -> ScriptLogging:
    """Return whether script stdout/stderr logging is enabled."""
    raw = get_setting_value(db, SETTING_SCRIPT_LOGGING)
    # Default: enabled
    enabled = raw.lower() == "true" if raw is not None else True
    return ScriptLogging(enabled=enabled)


@router.put("/logging")
def set_script_logging(payload: ScriptLogging, db: Session = Depends(get_db)) -> ScriptLogging:
    """Enable or disable script stdout/stderr logging."""
    upsert_setting(db, SETTING_SCRIPT_LOGGING, "true" if payload.enabled else "false")
    db.commit()
    log_user_action("Updated script logging setting", enabled=payload.enabled)
    return ScriptLogging(enabled=payload.enabled)
