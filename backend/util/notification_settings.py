"""How saved notification settings are read, whichever service they are for."""
import json
from typing import Any, Dict, Type, TypeVar

from pydantic import BaseModel, ValidationError
from sqlalchemy.orm import Session

from core.job_table import NOTIFICATION_FEATURES
from core.logging import LogTags, log_warning
from models.setting import get_setting

Feature = TypeVar("Feature", bound=BaseModel)


def saved_text(db: Session, key: str) -> str:
    """A saved setting's text, trimmed. Empty when it was never saved."""
    setting = get_setting(db, key)
    return str(setting.value or "").strip() if setting else ""


def saved_features(db: Session, key: str, service: str) -> Any:
    """A service's saved features as they were written. Nothing when they cannot be read."""
    saved = saved_text(db, key)
    if not saved:
        return None
    try:
        return json.loads(saved)
    except json.JSONDecodeError:
        log_warning(LogTags.API, f"The saved {service} notification features cannot be read; every feature is off")
        return None


def feature_settings(given: Any, model: Type[Feature]) -> Dict[str, Feature]:
    """Every feature's settings. One that is not given, or cannot be read, is a new install's."""
    features: Dict[str, Feature] = {}
    for key in NOTIFICATION_FEATURES:
        feature = given.get(key) if isinstance(given, dict) else None
        if isinstance(feature, BaseModel):
            feature = feature.model_dump()
        try:
            features[key] = model(**feature) if isinstance(feature, dict) else model()
        except (ValidationError, TypeError):
            features[key] = model()
    return features
