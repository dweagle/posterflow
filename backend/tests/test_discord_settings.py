"""The Discord settings have one reader: the Settings page and the sender see the same thing."""
import json
import re
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from core.job_table import NOTIFICATION_FEATURES
from models.setting import Setting
from services.discord_notifications import send_discord_notification, send_discord_workflow_summary
from util.discord_settings import DiscordNotificationFeatureConfig, discord_features, saved_discord_settings

BACKEND = Path(__file__).resolve().parent.parent
_HOOK = "https://discord.com/api/webhooks/1/abc"
_NEW_FEATURE = {
    "enabled": False, "on_success": True, "on_error": True, "include_summary": True, "include_details": True,
    "webhook_url": "", "mention": "", "mention_on_error": True, "mention_on_success": False, "mention_on_info": False,
}


def _store(db, **settings):
    db.add_all([
        Setting(key=f"discord_notifications_{name}", value=value if isinstance(value, str) else json.dumps(value))
        for name, value in settings.items()
    ])
    db.commit()


def _read(db):
    return saved_discord_settings(db).model_dump()


def _posted(db, feature="sync", event_type="success"):
    """What one message of this kind sends to Discord, or None when it is not sent."""
    with patch("services.discord_notifications.requests.post", return_value=MagicMock(status_code=204)) as post:
        sent = send_discord_notification(db, feature_key=feature, event_type=event_type, title="Sync done")
    assert sent is post.called
    return (post.call_args.args[0], post.call_args.kwargs["json"]) if sent else None


def test_an_install_that_saved_nothing_reads_as_off_with_every_feature_new(test_db):
    assert _read(test_db) == {
        "enabled": False, "webhook_url": "", "mention": "", "mention_on_error": True, "mention_on_success": False, "mention_on_info": False,
        "features": {name: _NEW_FEATURE for name in NOTIFICATION_FEATURES},
    }


def test_what_is_saved_is_read_back_with_the_real_webhooks(test_db):
    _store(
        test_db, enabled="true", webhook_url=f" {_HOOK} ", mention=" <@&5> ", mention_on_error="false", mention_on_success="true", mention_on_info="true",
        features={"sync": {"enabled": True, "webhook_url": f"{_HOOK}d", "mention": "<@7>", "on_error": False}, "idarr": {"on_success": False}},
    )
    read = _read(test_db)
    assert {name: read[name] for name in read if name != "features"} == {
        "enabled": True, "webhook_url": _HOOK, "mention": "<@&5>", "mention_on_error": False, "mention_on_success": True, "mention_on_info": True,
    }
    assert read["features"]["sync"] == {**_NEW_FEATURE, "enabled": True, "webhook_url": f"{_HOOK}d", "mention": "<@7>", "on_error": False}
    assert read["features"]["idarr"] == {**_NEW_FEATURE, "on_success": False}
    assert read["features"]["workflow"] == _NEW_FEATURE and list(read["features"]) == list(NOTIFICATION_FEATURES)


@pytest.mark.parametrize("saved, on", [("true", True), (" TRUE ", True), ("false", False), ("yes", False), ("", False)])
def test_a_switch_that_starts_off_is_on_only_when_saved_as_true(test_db, saved, on):
    _store(test_db, enabled=saved, mention_on_success=saved, mention_on_info=saved)
    read = _read(test_db)
    assert (read["enabled"], read["mention_on_success"], read["mention_on_info"]) == (on, on, on)


@pytest.mark.parametrize("saved, on", [("false", False), (" False ", False), ("true", True), ("no", True), ("", True)])
def test_the_ping_on_error_switch_starts_on_and_is_off_only_when_saved_as_false(test_db, saved, on):
    _store(test_db, mention_on_error=saved)
    assert _read(test_db)["mention_on_error"] is on


@pytest.mark.parametrize("saved", ["not json", "[]", "null", '"text"', "5"])
def test_features_that_cannot_be_read_are_every_feature_new(test_db, saved):
    _store(test_db, enabled="true", features=saved)
    assert _read(test_db)["features"] == {name: _NEW_FEATURE for name in NOTIFICATION_FEATURES}


def test_one_feature_that_cannot_be_read_is_new_and_the_others_are_kept():
    features = discord_features({
        "sync": {"enabled": True, "on_success": None},          # no on or off
        "idarr": {"enabled": True, "webhook_url": 5},            # no text
        "tools": "on",                                           # no settings at all
        "workflow": {"enabled": "true", "on_error": 0, "retired_field": 1},   # read as on and off, the unknown field left out
        "retired": {"enabled": True},
    })
    assert features["sync"] == features["idarr"] == features["tools"] == DiscordNotificationFeatureConfig()
    assert features["workflow"].model_dump() == {**_NEW_FEATURE, "enabled": True, "on_error": False}
    assert list(features) == list(NOTIFICATION_FEATURES)


def test_the_page_and_the_sender_follow_the_same_settings(client, test_db):
    # Saved by hand in ways the page never saves: read by one rule, the page shows what goes out
    _store(test_db, enabled="true", webhook_url=_HOOK, features={
        "sync": {"enabled": "false"},
        "idarr": {"enabled": True, "on_success": None},
        "tools": {"enabled": "yes", "on_success": "no"},
        "asset_upload": {"enabled": 1, "webhook_url": f" {_HOOK}d "},
    })
    shown = client.get("/api/settings/notifications/discord").json()["features"]

    assert shown["sync"]["enabled"] is False and _posted(test_db, "sync") is None
    assert shown["idarr"]["enabled"] is False and _posted(test_db, "idarr") is None
    assert (shown["tools"]["enabled"], shown["tools"]["on_success"]) == (True, False)
    assert _posted(test_db, "tools") is None and _posted(test_db, "tools", "error") is not None
    assert shown["asset_upload"]["enabled"] is True and _posted(test_db, "asset_upload")[0] == f"{_HOOK}d"


def test_a_feature_with_no_webhook_or_mention_of_its_own_uses_the_main_ones(client, test_db):
    saved = client.post("/api/settings/notifications/discord", json={
        "enabled": True, "webhook_url": _HOOK, "mention": "<@&5>", "mention_on_success": True,
        "features": {"sync": {"enabled": True}, "idarr": {"enabled": True, "webhook_url": f"{_HOOK}d", "mention": "<@7>"}, "workflow": {"enabled": True, "mention": "<@9>"}},
    })
    assert saved.status_code == 200, saved.text

    address, message = _posted(test_db, "sync")
    assert address == _HOOK and message["content"] == "<@&5>"
    # Its own mention comes with its own switches: a feature pings on an error unless told otherwise, and not on a success
    address, message = _posted(test_db, "idarr")
    assert address == f"{_HOOK}d" and "content" not in message
    assert _posted(test_db, "idarr", "error")[1]["content"] == "<@7>"

    with patch("services.discord_notifications.requests.post", return_value=MagicMock(status_code=204)) as post:
        assert send_discord_workflow_summary(test_db, embeds=[{"event_type": "error", "title": "Workflow failed"}]) is True
    assert post.call_args.args[0] == _HOOK and post.call_args.kwargs["json"]["content"] == "<@9>"


def test_saving_keeps_a_webhook_the_page_sent_back_as_the_mask(client, test_db):
    first = {"enabled": True, "webhook_url": _HOOK, "features": {"sync": {"enabled": True, "webhook_url": f"{_HOOK}d"}}}
    assert client.post("/api/settings/notifications/discord", json=first).status_code == 200
    shown = client.get("/api/settings/notifications/discord").json()
    assert shown["webhook_url"] == shown["features"]["sync"]["webhook_url"] == "***masked***"

    assert client.post("/api/settings/notifications/discord", json=shown).status_code == 200
    read = saved_discord_settings(test_db)
    assert read.webhook_url == _HOOK and read.features["sync"].webhook_url == f"{_HOOK}d" and read.features["idarr"].webhook_url == ""


def test_a_test_message_sent_with_the_mask_goes_to_the_saved_webhook(client):
    unsaved = client.post("/api/settings/notifications/discord/test", json={"enabled": True, "webhook_url": "***masked***", "features": {}})
    assert unsaved.status_code == 400 and unsaved.json() == {"detail": "Discord webhook URL is required"}

    assert client.post("/api/settings/notifications/discord", json={"enabled": True, "webhook_url": _HOOK, "features": {}}).status_code == 200
    with patch("api.settings.requests.post", return_value=SimpleNamespace(status_code=204, text="")) as post:
        sent = client.post("/api/settings/notifications/discord/test", json={"enabled": True, "webhook_url": "***masked***", "features": {}})
    assert sent.status_code == 200 and post.call_args.args == (_HOOK,)


def test_the_discord_settings_are_read_by_name_in_one_file_only():
    # Outside the reader a setting's name is written only to save it, or to say it is never answered in full
    elsewhere = sorted(
        (str(path.relative_to(BACKEND)), line.strip())
        for folder in ("api", "core", "models", "modules", "services", "util")
        for path in (BACKEND / folder).rglob("*.py")
        if path != BACKEND / "util" / "discord_settings.py"
        for line in path.read_text().splitlines()
        if "discord_notifications_" in line and "upsert_setting(" not in line
    )
    assert elsewhere == [
        ("api/settings.py", '"discord_notifications_features": ["webhook_url"],'),
        ("api/settings.py", '"discord_notifications_webhook_url",'),
    ]


def test_the_sender_spells_out_no_setting_of_its_own():
    # It reads the settings it is handed: a quoted setting name there would be a second copy of a default
    sender = (BACKEND / "services" / "discord_notifications.py").read_text()
    names = [*DiscordNotificationFeatureConfig.model_fields, "features"]
    assert [name for name in names if re.search(rf"""["']{name}["']""", sender)] == []
