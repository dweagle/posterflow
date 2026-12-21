"""The "Ping on info" switches: saved, read back, and followed when an info message goes out."""
import json
from unittest.mock import MagicMock, patch

from models.setting import Setting
from services.discord_notifications import send_discord_notification, send_discord_workflow_summary

_HOOK = "https://discord.com/api/webhooks/1/abc"


def _save(client, features, **settings):
    saved = client.post("/api/settings/notifications/discord", json={"enabled": True, "webhook_url": _HOOK, **settings, "features": features})
    assert saved.status_code == 200, saved.text


def _sent(db, event_type="info", feature="unmatched_assets"):
    """What goes to Discord for one message of this kind."""
    with patch("services.discord_notifications.requests.post", return_value=MagicMock(status_code=204)) as post:
        assert send_discord_notification(db, feature_key=feature, event_type=event_type, title="Unmatched Summary") is True
    return post.call_args.kwargs["json"]


def test_the_ping_on_info_switch_is_kept_when_saved(client):
    _save(client, {}, mention="<@&5>", mention_on_info=True)
    assert client.get("/api/settings/notifications/discord").json()["mention_on_info"] is True

    _save(client, {}, mention="<@&5>", mention_on_info=False)
    assert client.get("/api/settings/notifications/discord").json()["mention_on_info"] is False


def test_the_ping_on_info_switch_is_off_until_it_is_set(client):
    assert client.get("/api/settings/notifications/discord").json()["mention_on_info"] is False

    _save(client, {}, mention="<@&5>")
    assert client.get("/api/settings/notifications/discord").json()["mention_on_info"] is False


def test_an_info_message_pings_when_the_switch_is_on(client, test_db):
    _save(client, {"unmatched_assets": {"enabled": True}}, mention="<@&5>", mention_on_info=True)
    sent = _sent(test_db)
    assert sent["content"] == "<@&5>"
    assert sent["allowed_mentions"] == {"roles": ["5"]}


def test_an_info_message_does_not_ping_when_the_switch_is_off(client, test_db):
    _save(client, {"unmatched_assets": {"enabled": True}}, mention="<@&5>", mention_on_info=False)
    assert "content" not in _sent(test_db)


def test_an_install_that_never_saved_the_switch_does_not_ping_on_info(test_db):
    test_db.add_all([
        Setting(key="discord_notifications_enabled", value="true"),
        Setting(key="discord_notifications_webhook_url", value=_HOOK),
        Setting(key="discord_notifications_mention", value="<@&5>"),
        Setting(key="discord_notifications_features", value=json.dumps({"unmatched_assets": {"enabled": True}})),
    ])
    test_db.commit()
    assert "content" not in _sent(test_db)
    assert _sent(test_db, "error")["content"] == "<@&5>"


def test_a_features_own_ping_on_info_is_followed_for_its_own_mention(client, test_db):
    _save(client, {"unmatched_assets": {"enabled": True, "mention": "<@7>", "mention_on_info": True}}, mention="<@&5>", mention_on_info=False)
    sent = _sent(test_db)
    assert sent["content"] == "<@7>"
    assert sent["allowed_mentions"] == {"users": ["7"]}

    _save(client, {"unmatched_assets": {"enabled": True, "mention": "<@7>", "mention_on_info": False}}, mention="<@&5>", mention_on_info=True)
    assert "content" not in _sent(test_db)


def test_the_switch_leaves_the_error_and_success_pings_alone(client, test_db):
    _save(client, {"unmatched_assets": {"enabled": True}}, mention="<@&5>", mention_on_info=True)
    assert _sent(test_db, "error")["content"] == "<@&5>"
    assert "content" not in _sent(test_db, "success")


def test_a_workflow_summary_with_an_info_part_pings_when_the_switch_is_on(client, test_db):
    summary = [{"event_type": "info", "title": "Workflow Summary", "description": "Nothing to do", "fields": [], "color": 0x64B5F6}]

    def sent():
        with patch("services.discord_notifications.requests.post", return_value=MagicMock(status_code=204)) as post:
            assert send_discord_workflow_summary(test_db, embeds=summary) is True
        return post.call_args.kwargs["json"]

    _save(client, {"workflow": {"enabled": True}}, mention="<@&5>", mention_on_info=True)
    assert sent()["content"] == "<@&5>"

    _save(client, {"workflow": {"enabled": True}}, mention="<@&5>", mention_on_info=False)
    assert "content" not in sent()
