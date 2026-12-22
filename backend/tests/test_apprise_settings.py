"""The Apprise settings have one reader: the Settings page and the sender see the same thing."""
import json
import re
from pathlib import Path
from unittest.mock import patch

import pytest

from core.job_table import NOTIFICATION_FEATURES
from models.setting import Setting
from services.apprise_notifications import send_apprise_notification, send_apprise_workflow_summary
from util import apprise_settings, discord_settings
from util.apprise_settings import AppriseNotificationFeatureConfig, apprise_features, saved_apprise_settings

BACKEND = Path(__file__).resolve().parent.parent
_NEW_FEATURE = {"enabled": False, "on_success": True, "on_error": True, "include_summary": True, "include_details": True, "urls": "", "tags": ""}


def _store(db, **settings):
    db.add_all([
        Setting(key=f"apprise_notifications_{name}", value=value if isinstance(value, str) else json.dumps(value))
        for name, value in settings.items()
    ])
    db.commit()


def _read(db):
    return saved_apprise_settings(db).model_dump()


def _sent(db, feature="sync", event_type="success"):
    """Where one message of this kind goes and with which tags, or None when it is not sent."""
    with patch("services.apprise_notifications._notify", return_value=True) as notify:
        sent = send_apprise_notification(db, feature_key=feature, event_type=event_type, title="Sync done")
    assert sent is notify.called
    return (notify.call_args.args[0], notify.call_args.kwargs["tags"]) if sent else None


def test_an_install_that_saved_nothing_reads_as_off_with_every_feature_new(test_db):
    assert _read(test_db) == {"enabled": False, "urls": "", "features": {name: _NEW_FEATURE for name in NOTIFICATION_FEATURES}}


def test_what_is_saved_is_read_back_with_the_real_urls(test_db):
    _store(test_db, enabled=" TRUE ", urls="\n# home\nhome = json://a/x\n", features={
        "sync": {"enabled": True, "urls": "ntfy://topic", "tags": "urgent", "on_error": False},
        "idarr": {"on_success": False},
    })
    read = _read(test_db)
    assert (read["enabled"], read["urls"]) == (True, "# home\nhome = json://a/x")
    assert read["features"]["sync"] == {**_NEW_FEATURE, "enabled": True, "urls": "ntfy://topic", "tags": "urgent", "on_error": False}
    assert read["features"]["idarr"] == {**_NEW_FEATURE, "on_success": False}
    assert read["features"]["workflow"] == _NEW_FEATURE and list(read["features"]) == list(NOTIFICATION_FEATURES)


@pytest.mark.parametrize("saved", ["false", "yes", "1", ""])
def test_the_main_switch_is_on_only_when_saved_as_true(test_db, saved):
    _store(test_db, enabled=saved)
    assert _read(test_db)["enabled"] is False


@pytest.mark.parametrize("saved", ["not json", "[]", "null", '"text"', "5"])
def test_features_that_cannot_be_read_are_every_feature_new(test_db, saved):
    _store(test_db, enabled="true", features=saved)
    assert _read(test_db)["features"] == {name: _NEW_FEATURE for name in NOTIFICATION_FEATURES}


def test_one_feature_that_cannot_be_read_is_new_and_the_others_are_kept():
    features = apprise_features({
        "sync": {"enabled": True, "on_success": None},          # no on or off
        "idarr": {"enabled": True, "urls": None},                # no text
        "tools": "on",                                           # no settings at all
        "workflow": {"enabled": "true", "on_error": 0, "retired_field": 1},   # read as on and off, the unknown field left out
        "retired": {"enabled": True},
    })
    assert features["sync"] == features["idarr"] == features["tools"] == AppriseNotificationFeatureConfig()
    assert features["workflow"].model_dump() == {**_NEW_FEATURE, "enabled": True, "on_error": False}
    assert list(features) == list(NOTIFICATION_FEATURES)


def test_the_page_and_the_sender_follow_the_same_settings(client, test_db):
    # Saved by hand in ways the page never saves: read by one rule, the page shows what goes out
    _store(test_db, enabled="true", urls="json://a/x", features={
        "sync": {"enabled": "false"},
        "idarr": {"enabled": True, "on_success": None},
        "tools": {"enabled": "yes", "on_success": "no"},
        "asset_upload": {"enabled": 1, "urls": " ntfy://topic ", "tags": " urgent "},
    })
    shown = client.get("/api/settings/notifications/apprise").json()["features"]

    assert shown["sync"]["enabled"] is False and _sent(test_db, "sync") is None
    assert shown["idarr"]["enabled"] is False and _sent(test_db, "idarr") is None
    assert (shown["tools"]["enabled"], shown["tools"]["on_success"]) == (True, False)
    assert _sent(test_db, "tools") is None and _sent(test_db, "tools", "error") == ([("json://a/x", [])], [])
    assert shown["asset_upload"]["enabled"] is True and _sent(test_db, "asset_upload") == ([("ntfy://topic", [])], ["urgent"])


def test_the_workflow_summary_follows_the_workflow_features_settings(test_db):
    _store(test_db, enabled="true", urls="json://a/x", features={"workflow": {"enabled": True, "urls": "ntfy://topic", "tags": "urgent", "on_success": False}})
    steps = [{"event_type": "success", "title": "Sync"}, {"event_type": "error", "title": "Upload", "description": "Plex did not answer"}]
    with patch("services.apprise_notifications._notify", return_value=True) as notify:
        assert send_apprise_workflow_summary(test_db, embeds=steps) is True
    assert notify.call_args.args[0] == [("ntfy://topic", [])] and notify.call_args.kwargs["tags"] == ["urgent"]
    assert "Upload" in notify.call_args.kwargs["body"] and "Sync" not in notify.call_args.kwargs["body"]


def test_a_test_message_sent_with_the_mask_goes_to_the_saved_urls(client):
    unsaved = client.post("/api/settings/notifications/apprise/test", json={"enabled": True, "urls": "***masked***", "features": {}})
    assert unsaved.status_code == 400 and unsaved.json() == {"detail": "Add at least one Apprise URL to test"}

    assert client.post("/api/settings/notifications/apprise", json={"enabled": True, "urls": "json://a/x", "features": {}}).status_code == 200
    outcome = {"results": [{"name": "JSON", "url": "json://a/x", "ok": True}], "warnings": []}
    with patch("api.settings.send_apprise_test_notification", return_value=outcome) as send:
        sent = client.post("/api/settings/notifications/apprise/test", json={"enabled": True, "urls": "***masked***", "features": {}})
    assert sent.status_code == 200 and send.call_args.args == (["json://a/x"],)


def test_the_apprise_settings_are_read_by_name_in_one_file_only():
    # Outside the reader a setting's name is written only to save it, or to say it is never answered in full
    elsewhere = sorted(
        (str(path.relative_to(BACKEND)), line.strip())
        for folder in ("api", "core", "models", "modules", "services", "util")
        for path in (BACKEND / folder).rglob("*.py")
        if path != BACKEND / "util" / "apprise_settings.py"
        for line in path.read_text().splitlines()
        if "apprise_notifications_" in line and "upsert_setting(" not in line
    )
    assert elsewhere == [
        ("api/settings.py", '"apprise_notifications_features": ["urls"],'),
        ("api/settings.py", '"apprise_notifications_urls",'),
    ]


def test_the_sender_spells_out_no_setting_of_its_own():
    # It reads the settings it is handed: a quoted setting name there would be a second copy of a default
    sender = (BACKEND / "services" / "apprise_notifications.py").read_text()
    names = [*AppriseNotificationFeatureConfig.model_fields, "features"]
    assert [name for name in names if re.search(rf"""["']{name}["']""", sender)] == []


def test_both_services_read_their_features_by_the_one_rule():
    # Neither service's file reads a setting or a feature itself: the shared reader does
    for master in (apprise_settings, discord_settings):
        source = Path(master.__file__).read_text()
        assert "get_setting" not in source and "json.loads" not in source and "NOTIFICATION_FEATURES" not in source, master.__name__
