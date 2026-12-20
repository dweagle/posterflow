"""The base for a model a route answers with."""
from pydantic import BaseModel, ConfigDict


class AnswerModel(BaseModel):
    """An answer carries every field, so the frontend's type has the ones with a default as always there."""

    model_config = ConfigDict(json_schema_serialization_defaults_required=True)
