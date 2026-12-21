"""What each Tools page route answers with, whole."""
from models.job import Job
from models.tool_profile import ToolProfile
from modules.tools import TOOLS
from services.plex_bundles import plex_bundle_dir
from services.poster_tools import PosterTools
from test_tools_api import _TagArr, _arrs, _servers, _stub_queue

ALL_KINDS = ["poster", "background", "logo", "squareart", "card"]
RENAME = {"count": 25, "batch": False, "tag_name": "renamed", "ignore_tag": "rename-ignore", "scope": "files", "max_renames": 0, "scan_to_limit": False,
          "ignore_case": False, "ignore_punctuation": False, "allow_irregular": False, "hold_tba": True, "refresh_first": False, "title_filter": "",
          "notify": False, "notify_all": False}
UPGRADE = {"count": 5, "mode": "all", "search_unit": "seasons", "season_threshold": 50, "tag_name": "upgrade-searched", "ignore_tag": "upgrade-ignore",
           "monitored": "yes", "only_tags": "", "quality_profiles": "", "min_age_days": 0, "max_grabs": 0, "skip_queued": True, "title_filter": "",
           "notify": False, "notify_grabs_only": False}


def _profile_id(db, tool_id, name="Default"):
    return db.query(ToolProfile).filter(ToolProfile.tool_id == tool_id, ToolProfile.name == name).one().id


def test_the_tools_list_answers_with_these_fields_and_no_others(client, test_db, monkeypatch):
    _stub_queue(monkeypatch)
    _servers(test_db, "plex")
    _arrs(test_db, "sonarr")
    job_id = client.post("/api/tools/plex_reset_posters/run", json={"confirm": True}).json()["job_id"]
    answer = client.get("/api/tools").json()
    for group in answer["groups"]:
        for tool in group["tools"]:
            assert tool.pop("description") == TOOLS[tool["id"]].description  # a tool's own text, passed on as it is
    plex_reset = {"kinds": ["poster", "background", "logo", "squareart"], "posterflow_only": False, "check_all": False}
    other_reset = {"kinds": ["poster", "background", "logo"], "posterflow_only": False}
    assert answer == {"groups": [
        {"id": "plex", "label": "Plex", "instances": ["plex-srv"], "tools": [
            {"id": "plex_cleanup", "label": "Clean up Plex uploads", "job_type": "tools", "group": "plex", "confirm": None, "destructive": False,
             "dry_run": True, "kinds": ALL_KINDS, "run_label": "Clean", "per_instance": False, "instances": ["plex-srv"],
             "available": False, "reason": "Set the Plex Metadata folder for at least one server first.", "active_job": None,
             "profiles": [{"id": _profile_id(test_db, "plex_cleanup"), "name": "Default", "instance": None, "is_default": True, "settings": {"kinds": ALL_KINDS}}],
             "defaults": {"kinds": ALL_KINDS}},
            {"id": "plex_reset_posters", "label": "Reset Plex images", "job_type": "tools", "group": "plex", "confirm": "Yes, reset them", "destructive": True,
             "dry_run": True, "kinds": ALL_KINDS, "run_label": "Reset", "per_instance": False, "instances": ["plex-srv"],
             "available": True, "reason": "", "active_job": job_id,
             "profiles": [{"id": _profile_id(test_db, "plex_reset_posters"), "name": "Default", "instance": None, "is_default": True, "settings": plex_reset}],
             "defaults": plex_reset},
        ]},
        {"id": "jellyfin", "label": "Jellyfin", "instances": [], "tools": [
            {"id": "jellyfin_clean_image_cache", "label": "Clean Jellyfin image cache", "job_type": "tools", "group": "jellyfin", "confirm": None, "destructive": False,
             "dry_run": False, "kinds": [], "run_label": "Run", "per_instance": False, "instances": [],
             "available": False, "reason": "No Jellyfin server is configured.", "active_job": None, "profiles": [], "defaults": None},
            {"id": "jellyfin_reset_posters", "label": "Reset Jellyfin images", "job_type": "tools", "group": "jellyfin", "confirm": "Yes, reset them", "destructive": True,
             "dry_run": True, "kinds": ["poster", "background", "logo", "card"], "run_label": "Reset", "per_instance": False, "instances": [],
             "available": False, "reason": "No Jellyfin server is configured.", "active_job": None,
             "profiles": [{"id": _profile_id(test_db, "jellyfin_reset_posters"), "name": "Default", "instance": None, "is_default": True, "settings": other_reset}],
             "defaults": other_reset},
        ]},
        {"id": "tofa", "label": "Tofa", "instances": [], "tools": [
            {"id": "tofa_reset_posters", "label": "Reset Tofa images", "job_type": "tools", "group": "tofa", "confirm": "Yes, reset them", "destructive": True,
             "dry_run": True, "kinds": ["poster", "background", "logo", "card"], "run_label": "Reset", "per_instance": False, "instances": [],
             "available": False, "reason": "No Tofa server is configured.", "active_job": None,
             "profiles": [{"id": _profile_id(test_db, "tofa_reset_posters"), "name": "Default", "instance": None, "is_default": True, "settings": other_reset}],
             "defaults": other_reset},
        ]},
        {"id": "sonarr", "label": "Sonarr", "instances": ["sonarr-1"], "tools": [
            {"id": "sonarr_rename", "label": "Rename Sonarr files", "job_type": "tools", "group": "sonarr", "confirm": "Yes, rename them", "destructive": True,
             "dry_run": True, "kinds": [], "run_label": "Run", "per_instance": True, "instances": ["sonarr-1"],
             "available": True, "reason": "", "active_job": None,
             "profiles": [{"id": _profile_id(test_db, "sonarr_rename"), "name": "Default", "instance": "sonarr-1", "is_default": True, "settings": RENAME}],
             "defaults": RENAME},
            {"id": "sonarr_upgrade", "label": "Search Sonarr for upgrades", "job_type": "tools", "group": "sonarr", "confirm": "Yes, search", "destructive": False,
             "dry_run": True, "kinds": [], "run_label": "Search", "per_instance": True, "instances": ["sonarr-1"],
             "available": True, "reason": "", "active_job": None,
             "profiles": [{"id": _profile_id(test_db, "sonarr_upgrade"), "name": "Default", "instance": "sonarr-1", "is_default": True, "settings": UPGRADE}],
             "defaults": UPGRADE},
        ]},
        {"id": "radarr", "label": "Radarr", "instances": [], "tools": [
            {"id": "radarr_rename", "label": "Rename Radarr files", "job_type": "tools", "group": "radarr", "confirm": "Yes, rename them", "destructive": True,
             "dry_run": True, "kinds": [], "run_label": "Run", "per_instance": True, "instances": [],
             "available": False, "reason": "No Radarr instance is configured.", "active_job": None, "profiles": [], "defaults": RENAME},
            {"id": "radarr_upgrade", "label": "Search Radarr for upgrades", "job_type": "tools", "group": "radarr", "confirm": "Yes, search", "destructive": False,
             "dry_run": True, "kinds": [], "run_label": "Search", "per_instance": True, "instances": [],
             "available": False, "reason": "No Radarr instance is configured.", "active_job": None, "profiles": [], "defaults": UPGRADE},
        ]},
    ]}


def test_running_a_tool_answers_with_these_fields_and_no_others(client, test_db, monkeypatch):
    _stub_queue(monkeypatch)
    _servers(test_db, "jellyfin")
    answer = client.post("/api/tools/jellyfin_clean_image_cache/run").json()  # a run may send nothing at all
    assert answer == {"success": True, "job_id": test_db.query(Job).order_by(Job.id.desc()).first().id, "message": "Clean Jellyfin image cache queued."}
    answer = client.post("/api/tools/jellyfin_reset_posters/run", json={"confirm": True, "dry_run": True, "settings": {"kinds": ["logo"]}}).json()
    assert answer == {"success": True, "job_id": test_db.query(Job).order_by(Job.id.desc()).first().id, "message": "Reset Jellyfin images queued."}


def test_a_tool_profile_answers_with_these_fields_and_no_others(client, test_db):
    _servers(test_db, "plex", "jellyfin")
    _arrs(test_db, "sonarr", "radarr")
    made = client.post("/api/tools/sonarr_rename/profiles", json={"name": "Nightly", "instance": "sonarr-1", "settings": {"count": 10, "scope": "tba"}}).json()
    assert made == {"id": _profile_id(test_db, "sonarr_rename", "Nightly"), "name": "Nightly", "instance": "sonarr-1", "is_default": False,
                    "settings": {**RENAME, "count": 10, "scope": "tba"}}
    saved = client.put(f"/api/tools/sonarr_rename/profiles/{made['id']}", json={"name": "Weekly", "settings": {"count": 3}, "is_default": True}).json()
    assert saved == {"id": made["id"], "name": "Weekly", "instance": "sonarr-1", "is_default": True, "settings": {**RENAME, "count": 3}}
    assert client.delete(f"/api/tools/sonarr_rename/profiles/{made['id']}").json() == {"success": True}

    # Each kind of tool keeps settings of its own shape
    searched = client.post("/api/tools/radarr_upgrade/profiles", json={"name": "Old films", "instance": "radarr-1", "settings": {"mode": "cutoff", "monitored": "any", "min_age_days": 30}})
    assert searched.json() == {"id": _profile_id(test_db, "radarr_upgrade", "Old films"), "name": "Old films", "instance": "radarr-1", "is_default": False,
                               "settings": {**UPGRADE, "mode": "cutoff", "monitored": "any", "min_age_days": 30}}
    cleaned = client.post("/api/tools/plex_cleanup/profiles", json={"name": "Logos", "settings": {"kinds": ["logo"]}})
    assert cleaned.json() == {"id": _profile_id(test_db, "plex_cleanup", "Logos"), "name": "Logos", "instance": None, "is_default": False, "settings": {"kinds": ["logo"]}}
    jellyfin = client.post("/api/tools/jellyfin_reset_posters/profiles", json={"name": "Ours", "settings": {"kinds": ["card", "poster"], "posterflow_only": True}})
    assert jellyfin.json() == {"id": _profile_id(test_db, "jellyfin_reset_posters", "Ours"), "name": "Ours", "instance": None, "is_default": False,
                               "settings": {"kinds": ["poster", "card"], "posterflow_only": True}}
    plex = client.post("/api/tools/plex_reset_posters/profiles", json={"name": "Blank logos", "settings": {"kinds": ["logo"], "check_all": True}})
    assert plex.json() == {"id": _profile_id(test_db, "plex_reset_posters", "Blank logos"), "name": "Blank logos", "instance": None, "is_default": False,
                           "settings": {"kinds": ["logo"], "posterflow_only": False, "check_all": True}}


def test_an_arr_tag_list_answers_with_these_fields_and_no_others(client, test_db, monkeypatch):
    _arrs(test_db, "radarr")
    arr = _TagArr("radarr", [{"id": 2, "title": "Beta", "year": 2021, "tags": [1]}, {"id": 1, "title": "Alpha", "year": 0}])
    arr.tags = {"renamed": 1}
    monkeypatch.setattr("services.arr_renamer._connect", lambda inst, kind: arr)
    url, who = "/api/tools/radarr_rename/tagged", {"instance": "radarr-1", "tag": "renamed"}
    assert client.get(url, params=who).json() == {"instance": "radarr-1", "tag": "renamed", "items": [
        {"id": 1, "title": "Alpha", "year": None, "tagged": False}, {"id": 2, "title": "Beta", "year": 2021, "tagged": True}]}
    assert client.put(url, json={**who, "add": [1], "remove": [2]}).json() == {"success": True, "added": 1, "removed": 1}
    assert client.get("/api/tools/radarr_upgrade/titles", params={"instance": "radarr-1"}).json() == {"instance": "radarr-1", "items": [
        {"id": 1, "title": "Alpha", "year": None}, {"id": 2, "title": "Beta", "year": 2021}]}


def test_an_arr_instances_filter_choices_answer_with_these_fields_and_no_others(client, test_db, monkeypatch):
    _arrs(test_db, "sonarr")

    class Arr:
        url = "http://arr"

        def make_get_request(self, endpoint):
            return {"tag": [{"id": 3, "label": "kids"}, {"id": 2, "label": "4k"}],
                    "qualityprofile": [{"id": 9, "name": "Ultra-HD"}, {"id": 7, "name": "HD"}],
                    "series": [{"id": 1, "tags": [3], "qualityProfileId": 7}, {"id": 2, "qualityProfileId": 7}]}[endpoint.split("/api/v3/", 1)[1]]

    monkeypatch.setattr("services.arr_upgrader._connect", lambda inst, kind: Arr())
    assert client.get("/api/tools/sonarr_upgrade/arr-options", params={"instance": "sonarr-1"}).json() == {
        "instance": "sonarr-1",
        "tags": [{"name": "4k", "count": 0}, {"name": "kids", "count": 1}],
        "quality_profiles": [{"name": "HD", "count": 2}, {"name": "Ultra-HD", "count": 0}],
    }


def test_the_plex_metadata_folders_answer_with_these_fields_and_no_others(client, test_db):
    _servers(test_db, "plex")
    assert client.get("/api/tools/plex-metadata-paths").json() == {"instances": ["plex-srv"], "paths": {}}
    assert client.put("/api/tools/plex-metadata-paths", json={"paths": {"plex-srv": "/x/Metadata/", "": "/y"}}).json() == {
        "success": True, "paths": {"plex-srv": "/x/Metadata"}}
    assert client.get("/api/tools/plex-metadata-paths").json() == {"instances": ["plex-srv"], "paths": {"plex-srv": "/x/Metadata"}}


def test_checking_a_plex_metadata_folder_answers_with_these_fields_and_no_others(client, test_db, tmp_path, monkeypatch):
    def check(instance, path):
        return client.post("/api/tools/plex-metadata-paths/check", json={"instance": instance, "path": str(path)}).json()

    # A folder that will not do answers with the reason alone
    assert check("srv", tmp_path / "missing") == {"ok": False, "reason": "Folder not found (as Posterflow sees it)."}
    (tmp_path / "empty").mkdir()
    assert check("srv", tmp_path / "empty") == {"ok": False, "reason": "Not a Plex Metadata folder: no Movies or TV Shows folder inside."}
    (tmp_path / "pms" / "Metadata" / "TV Shows").mkdir(parents=True)
    assert check("srv", tmp_path / "pms") == {"ok": True, "reason": "Found the Metadata folder inside it.", "verified_title": None}

    # One of this server's own items has its bundle in the folder
    _servers(test_db, "plex")
    item = type("Item", (), {"item_id": "1", "item_type": "movie", "title": "Film", "guid": "plex://movie/xyz", "edition_title": None, "native": None})()
    fake = type("Client", (), {"get_library_items": lambda self, key: [item]})()
    monkeypatch.setattr("api.tools.create_media_server_client", lambda inst: fake)
    monkeypatch.setattr(PosterTools, "enabled_libraries", lambda self: {"plex-srv": [{"key": "1", "title": "Movies", "type": "movie", "enabled": True}]})
    root = tmp_path / "meta"
    (plex_bundle_dir(str(root), "plex://movie/xyz", "movie") / "Uploads" / "posters").mkdir(parents=True)
    assert check("plex-srv", root) == {"ok": True, "reason": "Connected to plex-srv. Found the Metadata folder.", "verified_title": "Film"}
    monkeypatch.setattr("api.tools.create_media_server_client", lambda inst: None)
    assert check("plex-srv", root) == {"ok": False, "reason": "Found the Metadata folder, but could not connect to plex-srv."}
