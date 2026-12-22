"""The base for a model a route answers with, and the answers more than one route file gives."""
from typing import Literal

from pydantic import BaseModel, ConfigDict

from models.job import JOB_STATUS_PENDING, JobStatus


# For a row a route builds as a plain dict: a key it leaves out stays left out, and a key no model names is refused
AS_BUILT = ConfigDict(extra="forbid")
# For a route that reads the request's bytes as one file: its `openapi_extra`, so the typed call sends a file
FILE_BODY = {"requestBody": {"required": True, "content": {"application/octet-stream": {"schema": {"type": "string", "format": "binary"}}}}}


class AnswerModel(BaseModel):
    """An answer carries every field, so the frontend's type has the ones with a default as always there."""

    model_config = ConfigDict(json_schema_serialization_defaults_required=True)


class Succeeded(BaseModel):
    """An answer that says only that the call worked."""

    success: Literal[True]


class JobStarted(BaseModel):
    """A job put in the queue."""

    success: Literal[True]
    job_id: int
    message: str
    status: JobStatus


def job_started(job_id: int, message: str) -> JobStarted:
    return JobStarted(success=True, job_id=job_id, message=message, status=JOB_STATUS_PENDING)
