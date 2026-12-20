"""The Maker Monitor's routes: its saved settings, its last result, and starting a run."""
import traceback
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from core.job_queue import job_queue
from core.logging import LogTags, log_error, log_user_action
from database import get_db
from models.job import JOB_TYPE_MAKER_MONITOR, create_job
from models.setting import upsert_setting
from modules.maker_monitor import (
    SETTING_MAKER_MONITOR_CONFIG,
    MakerMonitorConfig,
    MonitorAlert,
    MonitorAlertRefused,
    MonitorResultWithAlerts,
    _get_monitor_config,
    _sanitize_monitor_config,
    _send_monitor_error_notification,
    monitor_needed_count,
    monitor_result_with_alerts,
    run_maker_monitor_background_job,
    set_monitor_alert,
)
from services import tmdb

router = APIRouter(prefix="/api/maker-tools", tags=["maker-tools"])


class MakerMonitorRunRequest(BaseModel):
    config: MakerMonitorConfig | None = None
    save_config: bool = False


class MakerMonitorRunQueuedResponse(BaseModel):
    job_id: int
    message: str


class MonitorAlertRequest(BaseModel):
    library_name: str
    library_type: str
    tmdb_id: str
    season_number: int
    action: Literal["dismiss", "later", "restore"]
    remind_days: int | None = None


class MonitorNeededCount(BaseModel):
    count: int


@router.get("/monitor/config", response_model=MakerMonitorConfig)
def get_maker_monitor_config(db: Session = Depends(get_db)) -> MakerMonitorConfig:
    """Return saved Maker Tools monitor configuration."""
    return _get_monitor_config(db)


@router.get("/monitor/last-result")
def get_maker_monitor_last_result(db: Session = Depends(get_db)) -> MonitorResultWithAlerts | None:
    """Return the last successful monitor run result for UI reload persistence, or nothing before the first one."""
    return monitor_result_with_alerts(db)


@router.get("/monitor/needed-count", response_model=MonitorNeededCount)
def get_maker_monitor_needed_count(db: Session = Depends(get_db)) -> MonitorNeededCount:
    """The count behind the sidebar and Monitor tab badges."""
    return MonitorNeededCount(count=monitor_needed_count(db))


@router.post("/monitor/alert", response_model=MonitorAlert)
def change_maker_monitor_alert(request: MonitorAlertRequest, db: Session = Depends(get_db)) -> MonitorAlert:
    """Dismiss one premiere's alert, hold it for a later reminder, or restore it."""
    try:
        alert = set_monitor_alert(db, **request.model_dump())
    except MonitorAlertRefused as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        db.rollback()
        log_error(LogTags.MONITOR, f"Failed changing a maker monitor alert: {exc}\n{traceback.format_exc()}")
        raise HTTPException(status_code=500, detail="Failed to change the alert")
    if alert is None:
        raise HTTPException(status_code=404, detail="That premiere is not waiting for a poster in the last scan")
    log_user_action(
        f"Maker Monitor alert: {request.action}",
        library=request.library_name,
        tmdb_id=request.tmdb_id,
        season=request.season_number,
        remind_days=request.remind_days,
    )
    return alert


@router.post("/monitor/config", response_model=MakerMonitorConfig)
def save_maker_monitor_config(config: MakerMonitorConfig, db: Session = Depends(get_db)) -> MakerMonitorConfig:
    """Persist Maker Tools monitor configuration."""
    normalized = _sanitize_monitor_config(config.model_dump())

    try:
        # If a non-empty TMDB key was submitted, promote it to the global setting
        # and strip it from the per-config JSON so the canonical location is Settings → General.
        incoming_key = normalized.tmdb_api_key.strip()
        if incoming_key:
            upsert_setting(db, tmdb.KEY_SETTING, incoming_key)
        normalized = normalized.model_copy(update={"tmdb_api_key": ""})

        upsert_setting(db, SETTING_MAKER_MONITOR_CONFIG, normalized.model_dump_json())
        db.commit()
        log_user_action(
            "Saved Maker Tools monitor config",
            drive_count=len(normalized.drive_ids),
            lookahead_days=normalized.lookahead_days,
        )
        return normalized
    except Exception as exc:
        db.rollback()
        log_error(LogTags.MONITOR, f"Failed saving maker monitor config: {exc}\n{traceback.format_exc()}")
        raise HTTPException(status_code=500, detail="Failed to save monitor configuration")


@router.post("/monitor/run", response_model=MakerMonitorRunQueuedResponse)
def run_maker_monitor_scan(request: MakerMonitorRunRequest, db: Session = Depends(get_db)) -> MakerMonitorRunQueuedResponse:
    """Queue Maker Monitor scan and return immediately with a background job id."""
    resolved_config = _sanitize_monitor_config(request.config.model_dump() if request.config else _get_monitor_config(db).model_dump())

    try:
        queued_job = create_job(
            db,
            JOB_TYPE_MAKER_MONITOR,
            "Queued Maker Monitor scan",
        )

        log_user_action(
            "Started Maker Tools monitor scan",
            job_id=queued_job.id,
            drive_count=len(resolved_config.drive_ids),
            lookahead_days=resolved_config.lookahead_days,
        )

        job_queue.submit(
            run_maker_monitor_background_job,
            queued_job.id,
            queued_job.id,
            resolved_config.model_dump(),
            bool(request.save_config),
            True,
            db=db,
        )

        return MakerMonitorRunQueuedResponse(
            job_id=queued_job.id,
            message="Maker Monitor queued in background. Monitor progress via Jobs.",
        )
    except HTTPException:
        raise
    except Exception as exc:
        log_error(LogTags.MONITOR, f"Maker monitor run failed: {exc}\n{traceback.format_exc()}")
        _send_monitor_error_notification(db, exc)
        raise HTTPException(status_code=500, detail="Maker monitor scan failed")
