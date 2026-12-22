import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

import requests
from sqlalchemy.orm import Session

from core.job_table import NOTIFICATION_FEATURES
from core.logging import LogTags, log_debug, log_error, log_warning
from util.discord_settings import is_discord_webhook, saved_discord_settings


DISCORD_NOTIFICATION_FEATURES = list(NOTIFICATION_FEATURES)

SPACER_IMAGE_URL = "https://cdn.jsdelivr.net/gh/dweagle/extras@main/spacer.png"

EVENT_TITLE_PREFIX = {
    "success": "✅",
    "error": "❌",
    "start": "🚀",
    "end": "🏁",
    "info": "ℹ️",
}


def _build_mention_payload(mention: str) -> Tuple[str, Dict[str, Any]]:
    """Parse a mention string and return (content, allowed_mentions) for a Discord payload."""
    m = mention.strip()
    if not m:
        return "", {}
    if m == "@here":
        return "@here", {"parse": ["here"]}
    if m == "@everyone":
        return "@everyone", {"parse": ["everyone"]}
    user_match = re.match(r"^<@(\d+)>$", m)
    if user_match:
        return m, {"users": [user_match.group(1)]}
    role_match = re.match(r"^<@&(\d+)>$", m)
    if role_match:
        return m, {"roles": [role_match.group(1)]}
    # Bare snowflake — treat as user ID
    if re.match(r"^\d+$", m):
        return f"<@{m}>", {"users": [m]}
    return m, {}


def _truncate(value: str, max_length: int) -> str:
    if len(value) <= max_length:
        return value
    return f"{value[: max_length - 3]}..."


EMBED_LIMIT = 6000  # Discord: title, description, every field name and value, and the footer together


def _embed_size(embed: Dict[str, Any]) -> int:
    size = len(str(embed.get("title") or "")) + len(str(embed.get("description") or "")) + len(str((embed.get("footer") or {}).get("text") or ""))
    return size + sum(len(str(f.get("name") or "")) + len(str(f.get("value") or "")) for f in embed.get("fields") or [])


def _fit_embed(embed: Dict[str, Any], limit: int = EMBED_LIMIT - 100) -> None:
    """Shrink an embed to Discord's size limit in place: the longest field values are cut first,
    the description after them, so a long run report still goes out instead of being rejected."""
    fields = embed.get("fields") or []
    while _embed_size(embed) > limit and fields:
        longest = max(fields, key=lambda f: len(str(f.get("value") or "")))
        value = str(longest.get("value") or "")
        if len(value) <= 64:
            break
        longest["value"] = _truncate(value, max(64, len(value) - (_embed_size(embed) - limit)))
    if _embed_size(embed) > limit and embed.get("description"):
        embed["description"] = _truncate(str(embed["description"]), max(64, len(str(embed["description"])) - (_embed_size(embed) - limit)))


def _format_title(event_type: str, title: str) -> str:
    normalized = str(title or "").strip()
    lowered_title = normalized.lower()

    if "start" in lowered_title:
        prefix = EVENT_TITLE_PREFIX.get("start")
    elif any(token in lowered_title for token in ("finish", "completed", "complete", "done", "end")):
        prefix = EVENT_TITLE_PREFIX.get("end")
    else:
        prefix = EVENT_TITLE_PREFIX.get(str(event_type or "").strip().lower())

    if not normalized:
        normalized = "PosterFlow Notification"
    if prefix and not normalized.startswith(prefix):
        return f"{prefix} {normalized}"
    return normalized


def send_discord_notification(
    db: Session,
    *,
    feature_key: str,
    event_type: str,
    title: str,
    description: str = "",
    fields: Optional[List[Dict[str, Any]]] = None,
    color: int = 0x64B5F6,
    footer_text: str = "PosterFlow Notification",
    username: str = "PosterFlow",
    include_spacer_image: bool = True,
    mention: bool = True,
) -> bool:
    """Send a Discord notification if global and feature toggles allow it. `mention=False`
    leaves the ping out whatever the mention settings say."""
    try:
        config = saved_discord_settings(db)
        if not config.enabled:
            return False

        webhook_url = config.webhook_url
        if not is_discord_webhook(webhook_url):
            return False

        feature = config.features.get(feature_key)
        if feature is None or not feature.enabled:
            return False

        # Use feature-specific webhook if set, fall back to global
        if is_discord_webhook(feature.webhook_url):
            webhook_url = feature.webhook_url.strip()

        if event_type == "success" and not feature.on_success:
            return False
        if event_type == "error" and not feature.on_error:
            return False

        include_summary = feature.include_summary
        include_details = feature.include_details

        embed_fields: List[Dict[str, Any]] = []
        if include_details and fields:
            for field in fields[:25]:   # Discord's real limit; 10 dropped fields silently
                if not isinstance(field, dict):
                    continue
                name = _truncate(str(field.get("name", "Details")), 256)
                value = _truncate(str(field.get("value", "-")) or "-", 1024)
                inline = bool(field.get("inline", False))
                embed_fields.append({"name": name, "value": value, "inline": inline})

        embed: Dict[str, Any] = {
            "title": _truncate(_format_title(event_type, str(title)), 256),
            "color": int(color),
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "footer": {"text": _truncate(str(footer_text or "PosterFlow Notification"), 2048)},
        }
        if include_spacer_image:
            embed["image"] = {"url": SPACER_IMAGE_URL}

        if include_summary and description:
            embed["description"] = _truncate(str(description), 3500)
        if embed_fields:
            embed["fields"] = embed_fields
        _fit_embed(embed)

        payload = {
            "username": _truncate(str(username or "PosterFlow"), 80),
            "embeds": [embed],
        }

        # A feature with no mention of its own uses the main one, switches included
        mentions = feature if feature.mention.strip() else config
        mention_str = mentions.mention.strip()
        if mention_str and mention:
            should_mention = (
                (event_type == "error" and mentions.mention_on_error)
                or (event_type == "success" and mentions.mention_on_success)
                or (event_type == "info" and mentions.mention_on_info)
            )
            if should_mention:
                content, allowed_mentions = _build_mention_payload(mention_str)
                if content:
                    payload["content"] = content
                    if allowed_mentions:
                        payload["allowed_mentions"] = allowed_mentions

        response = requests.post(webhook_url, json=payload, timeout=10)
        if response.status_code not in (200, 204):
            log_warning(
                LogTags.API,
                "Discord notification rejected",
                feature=feature_key,
                status_code=response.status_code,
            )
            return False

        log_debug(LogTags.API, f"Discord notification sent ({feature_key}:{event_type})")
        return True
    except Exception as exc:
        log_error(LogTags.API, f"Failed to send Discord notification: {exc}")
        return False


def send_discord_workflow_summary(
    db: Session,
    *,
    embeds: List[Dict[str, Any]],
    username: str = "PosterFlow",
    footer_text: str = "PosterFlow Notification",
) -> bool:
    """Send multiple embeds in a single Discord POST, gated on the workflow feature toggle.

    Each item in ``embeds`` should be a dict with keys:
        event_type, title, description, fields (list), color
    """
    try:
        config = saved_discord_settings(db)
        if not config.enabled:
            return False

        webhook_url = config.webhook_url
        if not is_discord_webhook(webhook_url):
            return False

        feature = config.features.get("workflow")
        if feature is None or not feature.enabled:
            return False

        # Use workflow feature-specific webhook if set, fall back to global
        if is_discord_webhook(feature.webhook_url):
            webhook_url = feature.webhook_url.strip()

        include_summary = feature.include_summary
        include_details = feature.include_details

        built_embeds: List[Dict[str, Any]] = []
        for spec in embeds[:10]:
            event_type = str(spec.get("event_type") or "info")
            if event_type == "success" and not feature.on_success:
                continue
            if event_type == "error" and not feature.on_error:
                continue

            embed_fields: List[Dict[str, Any]] = []
            if include_details and spec.get("fields"):
                for field in spec["fields"][:25]:
                    if not isinstance(field, dict):
                        continue
                    name = _truncate(str(field.get("name", "Details")), 256)
                    value = _truncate(str(field.get("value") or "-"), 1024)
                    inline = bool(field.get("inline", False))
                    embed_fields.append({"name": name, "value": value, "inline": inline})

            embed: Dict[str, Any] = {
                "title": _truncate(_format_title(event_type, str(spec.get("title") or "PosterFlow")), 256),
                "color": int(spec.get("color") or 0x64B5F6),
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "footer": {"text": _truncate(str(footer_text), 2048)},
                "image": {"url": SPACER_IMAGE_URL},
            }
            desc = str(spec.get("description") or "")
            if include_summary and desc:
                embed["description"] = _truncate(desc, 3500)
            if embed_fields:
                embed["fields"] = embed_fields

            built_embeds.append(embed)

        if not built_embeds:
            return False

        payload = {
            "username": _truncate(str(username or "PosterFlow"), 80),
            "embeds": built_embeds,
        }

        # The workflow feature with no mention of its own uses the main one, switches included
        mentions = feature if feature.mention.strip() else config
        mention_str = mentions.mention.strip()
        if mention_str:
            should_mention = any(
                (str(spec.get("event_type") or "") == "error" and mentions.mention_on_error)
                or (str(spec.get("event_type") or "") == "success" and mentions.mention_on_success)
                or (str(spec.get("event_type") or "") == "info" and mentions.mention_on_info)
                for spec in embeds
            )
            if should_mention:
                content, allowed_mentions = _build_mention_payload(mention_str)
                if content:
                    payload["content"] = content
                    if allowed_mentions:
                        payload["allowed_mentions"] = allowed_mentions

        response = requests.post(webhook_url, json=payload, timeout=10)
        if response.status_code not in (200, 204):
            log_warning(
                LogTags.API,
                "Discord workflow summary notification rejected",
                status_code=response.status_code,
            )
            return False

        log_debug(LogTags.API, f"Discord workflow summary sent ({len(built_embeds)} embeds)")
        return True
    except Exception as exc:
        log_error(LogTags.API, f"Failed to send Discord workflow summary: {exc}")
        return False
