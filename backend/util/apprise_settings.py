"""The Apprise notification settings: their shape, and the one reader of what is saved."""
from typing import Any, Dict

from pydantic import BaseModel
from sqlalchemy.orm import Session

from util.api_models import AnswerModel
from util.notification_settings import feature_settings, saved_features, saved_text


class AppriseNotificationFeatureConfig(AnswerModel):
    enabled: bool = False
    on_success: bool = True
    on_error: bool = True
    include_summary: bool = True
    include_details: bool = True
    urls: str = ""
    tags: str = ""


class AppriseNotificationSettings(BaseModel):
    enabled: bool
    urls: str  # the saved ones as read here; the mask in a route's answer
    features: Dict[str, AppriseNotificationFeatureConfig]


def apprise_features(given: Any) -> Dict[str, AppriseNotificationFeatureConfig]:
    return feature_settings(given, AppriseNotificationFeatureConfig)


def saved_apprise_settings(db: Session) -> AppriseNotificationSettings:
    """The Apprise settings as they are saved, real URLs included."""
    return AppriseNotificationSettings(
        enabled=saved_text(db, "apprise_notifications_enabled").lower() == "true",
        urls=saved_text(db, "apprise_notifications_urls"),
        features=apprise_features(saved_features(db, "apprise_notifications_features", "Apprise")),
    )
