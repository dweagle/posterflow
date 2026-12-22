"""The Discord notification settings: their shape, and the one reader of what is saved."""
import json
from typing import Any, Dict

from pydantic import BaseModel, ValidationError
from sqlalchemy.orm import Session

from core.job_table import NOTIFICATION_FEATURES
from core.logging import LogTags, log_warning
from models.setting import get_setting
from util.api_models import AnswerModel


class DiscordNotificationFeatureConfig(AnswerModel):
    enabled: bool = False
    on_success: bool = True
    on_error: bool = True
    include_summary: bool = True
    include_details: bool = True
    webhook_url: str = ""
    mention: str = ""
    mention_on_error: bool = True
    mention_on_success: bool = False
    mention_on_info: bool = False


class DiscordNotificationSettings(BaseModel):
    enabled: bool
    webhook_url: str  # the saved one as read here; the mask in a route's answer
    mention: str
    mention_on_error: bool
    mention_on_success: bool
    mention_on_info: bool
    features: Dict[str, DiscordNotificationFeatureConfig]


def is_discord_webhook(webhook_url: Any) -> bool:
    return str(webhook_url or "").strip().startswith(("https://discord.com/api/webhooks/", "https://discordapp.com/api/webhooks/"))


def discord_features(given: Any) -> Dict[str, DiscordNotificationFeatureConfig]:
    """Every feature's settings. One that is not given, or cannot be read, is a new install's."""
    features: Dict[str, DiscordNotificationFeatureConfig] = {}
    for key in NOTIFICATION_FEATURES:
        feature = given.get(key) if isinstance(given, dict) else None
        if isinstance(feature, BaseModel):
            feature = feature.model_dump()
        try:
            features[key] = DiscordNotificationFeatureConfig(**feature) if isinstance(feature, dict) else DiscordNotificationFeatureConfig()
        except (ValidationError, TypeError):
            features[key] = DiscordNotificationFeatureConfig()
    return features


def _saved_text(db: Session, key: str) -> str:
    setting = get_setting(db, key)
    return str(setting.value or "").strip() if setting else ""


def _saved_features(db: Session) -> Any:
    saved = _saved_text(db, "discord_notifications_features")
    if not saved:
        return None
    try:
        return json.loads(saved)
    except json.JSONDecodeError:
        log_warning(LogTags.API, "The saved Discord notification features cannot be read; every feature is off")
        return None


def saved_discord_settings(db: Session) -> DiscordNotificationSettings:
    """The Discord settings as they are saved, real webhooks included. A switch never saved is a new install's."""
    return DiscordNotificationSettings(
        enabled=_saved_text(db, "discord_notifications_enabled").lower() == "true",
        webhook_url=_saved_text(db, "discord_notifications_webhook_url"),
        mention=_saved_text(db, "discord_notifications_mention"),
        mention_on_error=_saved_text(db, "discord_notifications_mention_on_error").lower() != "false",
        mention_on_success=_saved_text(db, "discord_notifications_mention_on_success").lower() == "true",
        mention_on_info=_saved_text(db, "discord_notifications_mention_on_info").lower() == "true",
        features=discord_features(_saved_features(db)),
    )
