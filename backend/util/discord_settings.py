"""The Discord notification settings: their shape, and the one reader of what is saved."""
from typing import Any, Dict

from pydantic import BaseModel
from sqlalchemy.orm import Session

from util.api_models import AnswerModel
from util.notification_settings import feature_settings, saved_features, saved_text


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
    return feature_settings(given, DiscordNotificationFeatureConfig)


def saved_discord_settings(db: Session) -> DiscordNotificationSettings:
    """The Discord settings as they are saved, real webhooks included. A switch never saved is a new install's."""
    return DiscordNotificationSettings(
        enabled=saved_text(db, "discord_notifications_enabled").lower() == "true",
        webhook_url=saved_text(db, "discord_notifications_webhook_url"),
        mention=saved_text(db, "discord_notifications_mention"),
        mention_on_error=saved_text(db, "discord_notifications_mention_on_error").lower() != "false",
        mention_on_success=saved_text(db, "discord_notifications_mention_on_success").lower() == "true",
        mention_on_info=saved_text(db, "discord_notifications_mention_on_info").lower() == "true",
        features=discord_features(saved_features(db, "discord_notifications_features", "Discord")),
    )
