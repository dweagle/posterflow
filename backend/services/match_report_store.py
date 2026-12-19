"""Finished match reports, kept on the report's own job record.

The report is a one-off diagnostic, read back once by the modal. Its job keeps it for an hour
after the job ends; the record's status and progress are the job's own.
"""
import json
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional

from fastapi.encoders import jsonable_encoder
from sqlalchemy.orm import Session

from models.job import Job

REPORT_TTL_SECONDS = 60 * 60


def _kept_since(now: Optional[datetime]) -> datetime:
    return (now or datetime.now(timezone.utc)) - timedelta(seconds=REPORT_TTL_SECONDS)


def store_report(db: Session, job: Job, payload: Dict[str, Any], *, now: Optional[datetime] = None) -> None:
    """Put a report on its job, in the form the page is sent, and drop the reports past their hour.
    The caller's next commit saves it, with the job's end."""
    db.query(Job).filter(Job.result.isnot(None), Job.completed_at < _kept_since(now)).update({"result": None}, synchronize_session=False)
    job.result = json.dumps(jsonable_encoder(payload))


def get_report(job: Job, *, now: Optional[datetime] = None) -> Optional[Dict[str, Any]]:
    """A finished job's report, while its hour lasts."""
    if not job.result or job.completed_at is None or job.completed_at <= _kept_since(now):
        return None
    return json.loads(job.result)
