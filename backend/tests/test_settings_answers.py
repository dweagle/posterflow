"""What the settings routes that answer plain data answer with, whole."""
import json
from types import SimpleNamespace
from unittest.mock import patch

from core.app_timezone import get_app_timezone, timezone_names
from core.config import Settings, settings as app_settings
from models.setting import Setting

_FEATURES = ("workflow", "sync", "asset_renamer", "unmatched_assets", "asset_upload", "idarr", "maker_monitor", "tools", "system_errors")
_DISCORD_FEATURE = {
    "enabled": False, "on_success": True, "on_error": True, "include_summary": True, "include_details": True,
    "webhook_url": "", "mention": "", "mention_on_error": True, "mention_on_success": False, "mention_on_info": False,
}
_APPRISE_FEATURE = {"enabled": False, "on_success": True, "on_error": True, "include_summary": True, "include_details": True, "urls": "", "tags": ""}
_HOOK = "https://discord.com/api/webhooks/1/abc"


def _features(default, **changed):
    return {key: {**default, **changed.get(key, {})} for key in _FEATURES}


def _store(db, **settings):
    db.add_all([Setting(key=key, value=value if isinstance(value, str) else json.dumps(value)) for key, value in settings.items()])
    db.commit()


def test_the_discord_settings_answer_with_these_fields_and_no_others(client, test_db):
    assert client.get("/api/settings/notifications/discord").json() == {
        "enabled": False, "webhook_url": "", "mention": "", "mention_on_error": True, "mention_on_success": False, "mention_on_info": False,
        "features": _features(_DISCORD_FEATURE),
    }

    _store(
        test_db,
        discord_notifications_enabled="true",
        discord_notifications_webhook_url=_HOOK,
        discord_notifications_mention=" <@&5> ",
        discord_notifications_mention_on_error="false",
        discord_notifications_mention_on_success="true",
        discord_notifications_mention_on_info="true",
        discord_notifications_features={
            "sync": {"enabled": True, "webhook_url": f"{_HOOK}d", "mention": "<@7>", "mention_on_info": True},
            "idarr": {"on_success": False},
            "retired": {"enabled": True},
        },
    )
    assert client.get("/api/settings/notifications/discord").json() == {
        "enabled": True, "webhook_url": "***masked***", "mention": "<@&5>", "mention_on_error": False, "mention_on_success": True, "mention_on_info": True,
        "features": _features(
            _DISCORD_FEATURE,
            sync={"enabled": True, "webhook_url": "***masked***", "mention": "<@7>", "mention_on_info": True},
            idarr={"on_success": False},
        ),
    }


def test_saving_the_discord_settings_answers_with_a_message(client):
    saved = client.post("/api/settings/notifications/discord", json={"enabled": True, "webhook_url": _HOOK, "features": {"sync": {"enabled": True}}})
    assert saved.status_code == 200
    assert saved.json() == {"message": "Discord notification settings saved"}


def test_a_discord_test_answers_with_these_fields_and_no_others(client):
    with patch("api.settings.requests.post", return_value=SimpleNamespace(status_code=204, text="")) as post:
        sent = client.post("/api/settings/notifications/discord/test", json={"enabled": True, "webhook_url": _HOOK, "features": {"sync": {"enabled": True}}})
    assert sent.status_code == 200
    assert sent.json() == {"success": True, "message": "Discord test notification sent successfully"}
    assert post.call_args.args == (_HOOK,)


def test_the_apprise_settings_answer_with_these_fields_and_no_others(client, test_db):
    assert client.get("/api/settings/notifications/apprise").json() == {"enabled": False, "urls": "", "features": _features(_APPRISE_FEATURE)}

    _store(
        test_db,
        apprise_notifications_enabled="true",
        apprise_notifications_urls="json://a/x",
        apprise_notifications_features={"sync": {"enabled": True, "urls": "json://b/y", "tags": "urgent"}, "retired": {"enabled": True}},
    )
    assert client.get("/api/settings/notifications/apprise").json() == {
        "enabled": True, "urls": "***masked***",
        "features": _features(_APPRISE_FEATURE, sync={"enabled": True, "urls": "***masked***", "tags": "urgent"}),
    }


def test_saving_the_apprise_settings_answers_with_a_message(client):
    saved = client.post("/api/settings/notifications/apprise", json={"enabled": True, "urls": "json://a/x", "features": {"sync": {"enabled": True}}})
    assert saved.status_code == 200
    assert saved.json() == {"message": "Apprise notification settings saved"}


def test_an_apprise_test_answers_with_these_fields_and_no_others(client):
    body = {"enabled": True, "urls": "json://a/x\nntfy://topic", "features": {}}
    both = {"results": [{"name": "JSON", "url": "json://a/x", "ok": True}, {"name": "Ntfy", "url": "ntfy://topic", "ok": True}], "warnings": []}
    with patch("api.settings.send_apprise_test_notification", return_value=both):
        sent = client.post("/api/settings/notifications/apprise/test", json=body)
    assert sent.json() == {"success": True, "message": "Apprise test notification sent to 2 services"}

    with patch("api.settings.send_apprise_test_notification", return_value={"results": both["results"][:1], "warnings": []}):
        sent = client.post("/api/settings/notifications/apprise/test", json=body)
    assert sent.json() == {"success": True, "message": "Apprise test notification sent to 1 service"}

    one = {"results": [{"name": "JSON", "url": "json://a/x", "ok": True}, {"name": "Ntfy", "url": "ntfy://topic", "ok": False}], "warnings": ["ntfy refused the topic"]}
    with patch("api.settings.send_apprise_test_notification", return_value=one):
        sent = client.post("/api/settings/notifications/apprise/test", json=body)
    assert sent.json() == {"success": True, "message": "Apprise test sent to 1 of 2 services. Failed: Ntfy. ntfy refused the topic"}


def test_the_settings_answer_is_every_setting_by_name_with_secrets_masked(client, test_db):
    _store(test_db, poster_destination="remote:posters", tmdb_api_key="real-key", plex_instances=[{"name": "Plex", "url": "http://plex:32400", "api_key": "real-token"}])
    answer = client.get("/api/settings/").json()
    assert answer == {
        "poster_destination": "remote:posters",
        "tmdb_api_key": "***masked***",
        "plex_instances": json.dumps([{"name": "Plex", "url": "http://plex:32400", "api_key": "***masked***"}]),
        "effective_timezone": str(get_app_timezone()),
    }


def test_the_timezone_list_answers_with_names_only(client):
    zones = client.get("/api/settings/timezones").json()
    assert zones == timezone_names()
    assert all(isinstance(zone, str) for zone in zones)


def test_a_revealed_setting_answers_with_these_fields_and_no_others(client, test_db):
    _store(
        test_db,
        tmdb_api_key="real-key",
        plex_instances=[{"name": "Plex", "url": "http://plex:32400", "api_key": "real-token"}],
        apprise_notifications_features={"sync": {"urls": "json://b/y"}},
        community_discord_identity={"discord_token": "real-discord"},
    )

    def reveal(**asked):
        return client.post("/api/settings/reveal", json=asked).json()

    assert reveal(setting_key="tmdb_api_key") == {"setting_key": "tmdb_api_key", "field": None, "instance_name": None, "value": "real-key"}
    assert reveal(setting_key="fanart_api_key") == {"setting_key": "fanart_api_key", "field": None, "instance_name": None, "value": ""}
    assert reveal(setting_key="plex_instances", instance_name="Plex", index=0) == {
        "setting_key": "plex_instances", "field": "api_key", "instance_name": None, "value": "real-token",
    }
    assert reveal(setting_key="radarr_instances", index=0) == {"setting_key": "radarr_instances", "field": "api_key", "instance_name": None, "value": ""}
    assert reveal(setting_key="apprise_notifications_features", field="urls", instance_name=" sync ") == {
        "setting_key": "apprise_notifications_features", "field": "urls", "instance_name": "sync", "value": "json://b/y",
    }
    assert reveal(setting_key="community_discord_identity") == {
        "setting_key": "community_discord_identity", "field": "discord_token", "instance_name": None, "value": "real-discord",
    }


def test_saving_settings_answers_with_a_message_and_the_number_saved(client):
    saved = client.post("/api/settings/bulk", json={"poster_destination": "remote:posters", "google_client_id": "id", "not_a_setting": "x"})
    assert saved.json() == {"message": "Settings saved", "count": 2}
    assert client.post("/api/settings/bulk", json={"not_a_setting": "x"}).json() == {"message": "Settings saved", "count": 0}


def test_the_saved_libraries_answer_with_these_fields_and_no_others(client, test_db):
    assert client.get("/api/settings/plex-libraries").json() == {"configs": []}

    _store(test_db, plex_library_config=[
        {"instance_name": "plex", "libraries": [
            {"title": "Movies", "key": 1, "type": "movie", "enabled": True},
            {"title": "Music", "key": 2, "type": "artist", "enabled": False},
            {"title": "Old Shows", "key": 3, "enabled": False},
        ]},
        {"instance_name": "jf", "libraries": [
            {"title": "Shows", "key": "b2", "type": "show", "enabled": True},
            {"title": "Collections", "key": "c3", "type": "boxsets", "enabled": True},
        ]},
    ])
    assert client.get("/api/settings/plex-libraries").json() == {"configs": [
        {"instance_name": "plex", "libraries": [
            {"title": "Movies", "key": 1, "type": "movie", "enabled": True},
            {"title": "Old Shows", "key": 3, "type": None, "enabled": False},
        ]},
        {"instance_name": "jf", "libraries": [{"title": "Shows", "key": "b2", "type": "show", "enabled": True}]},
    ]}


def test_saving_a_servers_libraries_answers_with_a_message_and_the_server(client):
    saved = client.post("/api/settings/plex-libraries", json={"instance_name": "plex", "libraries": [{"title": "Movies", "key": 1, "type": "movie", "enabled": True}]})
    assert saved.json() == {"message": "Library configuration saved", "instance": "plex"}


def test_the_upload_routing_map_answers_with_these_fields_and_no_others(client):
    assert client.get("/api/settings/asset-upload-instance-map").json() == {"map": {}}

    saved = client.post("/api/settings/asset-upload-instance-map", json={"map": {
        " Radarr-4K ": [{"plex_instance": " Main ", "library_key": " 3 "}, {"plex_instance": "", "library_key": "4"}],
        "Radarr-Empty": [],
    }})
    routing = {"Radarr-4K": [{"plex_instance": "Main", "library_key": "3"}]}
    assert saved.json() == {"message": "Instance routing map saved", "map": routing}
    assert client.get("/api/settings/asset-upload-instance-map").json() == {"map": routing}


def test_the_poster_and_artwork_folders_answer_with_these_fields_and_no_others(client, monkeypatch, tmp_path):
    monkeypatch.setattr(app_settings, "gdrive_dir", app_settings.gdrive_dir)
    monkeypatch.setattr(app_settings, "artwork_gdrive_dir", app_settings.artwork_gdrive_dir)
    monkeypatch.setattr("api.settings.running_in_container", lambda: True)
    posters, artwork = tmp_path / "posters", tmp_path / "artwork"

    assert client.get("/api/settings/gdrive-storage").json() == {
        "path": "", "default_path": str(app_settings.config_dir / "posters" / "gdrive"), "is_docker": True,
    }
    assert client.post("/api/settings/gdrive-storage", json={"path": f" {posters} "}).json() == {"path": str(posters)}
    assert client.get("/api/settings/gdrive-storage").json() == {
        "path": str(posters), "default_path": str(app_settings.config_dir / "posters" / "gdrive"), "is_docker": True,
    }
    assert client.post("/api/settings/gdrive-storage", json={"path": ""}).json() == {"path": str(Settings().gdrive_dir)}

    assert client.get("/api/settings/artwork-gdrive-storage").json() == {
        "path": "", "default_path": str(app_settings.config_dir / "artwork" / "gdrive"), "is_docker": True,
    }
    assert client.post("/api/settings/artwork-gdrive-storage", json={"path": str(artwork)}).json() == {"path": str(artwork)}
    monkeypatch.setattr("api.settings.running_in_container", lambda: False)
    assert client.get("/api/settings/gdrive-storage").json()["is_docker"] is False
    assert client.get("/api/settings/artwork-gdrive-storage").json() == {
        "path": str(artwork), "default_path": str(app_settings.config_dir / "artwork" / "gdrive"), "is_docker": False,
    }
    assert client.post("/api/settings/artwork-gdrive-storage", json={"path": ""}).json() == {"path": str(Settings().artwork_gdrive_dir)}


def test_the_backup_folder_answers_with_these_fields_and_no_others(client, monkeypatch, tmp_path):
    monkeypatch.setattr("api.settings.running_in_container", lambda: True)
    backups = str(app_settings.config_dir / "backups")
    assert client.get("/api/settings/backup-storage").json() == {"path": "", "retention": 7, "default_path": backups, "is_docker": True}

    kept = tmp_path / "kept"
    assert client.post("/api/settings/backup-storage", json={"path": f" {kept} ", "retention": 3}).json() == {
        "path": str(kept), "retention": 3, "default_path": backups,
    }
    assert client.get("/api/settings/backup-storage").json() == {"path": str(kept), "retention": 3, "default_path": backups, "is_docker": True}
    assert client.post("/api/settings/backup-storage", json={"path": "", "retention": 5}).json() == {"path": "", "retention": 5, "default_path": backups}


def test_uploading_a_service_account_answers_with_a_message_and_where_it_was_kept(client, test_db, tmp_path, monkeypatch):
    monkeypatch.setattr(app_settings, "config_dir", tmp_path)

    answer = client.post("/api/settings/service-account/upload", files={"file": ("my account.json", b'{"type":"service_account"}', "application/json")}).json()

    kept = list((tmp_path / "service_accounts").glob("my_account_*.json"))
    assert len(kept) == 1
    assert answer == {"message": "Service account JSON uploaded successfully", "path": str(kept[0])}
