"""Unified Asset Renamer: /asset-rename endpoint dispatch + flow-config forward-map."""

import json

from models.drive import Drive
from models.job import Job
from models.setting import Setting
from api.asset_manager import _normalize_flow_config


def _set_include(test_db, include):
    test_db.add(Setting(key="asset_renamer_include", value=json.dumps(include)))
    test_db.commit()


def _set_priority(test_db, subscribed=True):
    """A poster drive priority naming one drive."""
    drive = Drive(name="Maker", drive_id="maker-1", style_type="MM2K", subscribed=subscribed)
    test_db.add(drive)
    test_db.commit()
    test_db.add(Setting(key="poster_drive_priority", value=json.dumps({"drive_ids": [drive.id]})))
    test_db.commit()


def _capture(monkeypatch):
    calls = []

    def _submit(fn, *a, **k):
        calls.append({"fn": fn.__name__, "config": a[-1] if a else None})

    monkeypatch.setattr("api.asset_rename.job_queue.submit", _submit)
    return calls


def test_asset_rename_posters_only(client, test_db, monkeypatch):
    _set_include(test_db, ["posters"])
    _set_priority(test_db)
    calls = _capture(monkeypatch)
    resp = client.post("/api/posterflow/asset-rename", json={"dry_run": True})
    assert resp.status_code == 200
    # One merged Asset Renamer job now handles every selected type.
    assert [j["type"] for j in resp.json()["jobs"]] == ["assets"]
    assert [c["fn"] for c in calls] == ["run_rename_background_job"]
    assert calls[0]["config"]["include"] == ["posters"]


def test_asset_rename_artwork_only(client, test_db, monkeypatch):
    _set_include(test_db, ["logo", "background"])
    calls = _capture(monkeypatch)
    resp = client.post("/api/posterflow/asset-rename", json={"dry_run": False})
    assert resp.status_code == 200
    assert [j["type"] for j in resp.json()["jobs"]] == ["assets"]
    assert [c["fn"] for c in calls] == ["run_rename_background_job"]
    assert calls[0]["config"]["include"] == ["logo", "background"]


def test_asset_rename_both(client, test_db, monkeypatch):
    _set_include(test_db, ["posters", "logo", "squareart"])
    _set_priority(test_db)
    calls = _capture(monkeypatch)
    resp = client.post("/api/posterflow/asset-rename", json={"dry_run": False})
    assert resp.status_code == 200
    assert [j["type"] for j in resp.json()["jobs"]] == ["assets"]
    assert [c["fn"] for c in calls] == ["run_rename_background_job"]
    assert calls[0]["config"]["include"] == ["posters", "logo", "squareart"]


def test_asset_rename_default_is_posters(client, test_db, monkeypatch):
    _set_priority(test_db)
    calls = _capture(monkeypatch)  # no asset_renamer_include set
    resp = client.post("/api/posterflow/asset-rename", json={"dry_run": True})
    assert resp.status_code == 200
    assert [j["type"] for j in resp.json()["jobs"]] == ["assets"]
    assert [c["fn"] for c in calls] == ["run_rename_background_job"]
    assert calls[0]["config"]["include"] == ["posters"]


def test_asset_rename_noop_when_nothing_selected(client, test_db, monkeypatch):
    _set_include(test_db, [])
    calls = _capture(monkeypatch)
    resp = client.post("/api/posterflow/asset-rename", json={"dry_run": True})
    assert resp.status_code == 200
    assert resp.json()["jobs"] == []
    assert calls == []


def test_a_poster_run_saves_a_job_under_the_renamers_name(client, test_db, monkeypatch):
    _set_priority(test_db)
    _capture(monkeypatch)

    job_id = client.post("/api/posterflow/asset-rename", json={"dry_run": False}).json()["job_id"]

    assert test_db.query(Job).filter(Job.id == job_id).one().job_type == "asset_renamer"


def test_a_poster_run_is_refused_before_a_job_is_made_when_no_drive_priority_is_set(client, test_db, monkeypatch):
    calls = _capture(monkeypatch)

    resp = client.post("/api/posterflow/asset-rename", json={"dry_run": False})

    assert resp.status_code == 400
    assert "No drive priority configured" in resp.json()["detail"]
    assert calls == [] and test_db.query(Job).count() == 0


def test_a_poster_run_is_refused_when_the_drive_priority_does_not_parse(client, test_db, monkeypatch):
    test_db.add(Setting(key="poster_drive_priority", value="{invalid-json"))
    test_db.commit()
    calls = _capture(monkeypatch)

    resp = client.post("/api/posterflow/asset-rename", json={"dry_run": False})

    assert resp.status_code == 400
    assert "Drive priority configuration is invalid" in resp.json()["detail"]
    assert calls == []


def test_a_poster_run_is_refused_when_the_drive_priority_is_empty(client, test_db, monkeypatch):
    test_db.add(Setting(key="poster_drive_priority", value=json.dumps({"drive_ids": []})))
    test_db.commit()
    calls = _capture(monkeypatch)

    resp = client.post("/api/posterflow/asset-rename", json={"dry_run": False})

    assert resp.status_code == 400
    assert "Drive priority list is empty" in resp.json()["detail"]
    assert calls == []


def test_a_poster_run_is_refused_when_no_priority_drive_is_subscribed(client, test_db, monkeypatch):
    _set_priority(test_db, subscribed=False)
    calls = _capture(monkeypatch)

    resp = client.post("/api/posterflow/asset-rename", json={"dry_run": False})

    assert resp.status_code == 400
    assert "No drives in priority list are subscribed" in resp.json()["detail"]
    assert calls == []


def test_an_artwork_only_run_needs_no_poster_drive_priority(client, test_db, monkeypatch):
    _set_include(test_db, ["logo"])
    calls = _capture(monkeypatch)

    resp = client.post("/api/posterflow/asset-rename", json={"dry_run": False})

    assert resp.status_code == 200
    assert [c["fn"] for c in calls] == ["run_rename_background_job"]


# ── flow-config forward-map (legacy split rename steps → rename_assets) ───────

def test_normalize_forward_maps_legacy_rename_keys():
    legacy = {
        "rename_posters": {"enabled": True, "stop_on_error": True},
        "rename_artwork": {"enabled": False, "stop_on_error": False},
    }
    n = _normalize_flow_config(legacy)
    assert "rename_assets" in n
    assert n["rename_assets"]["enabled"] is True  # posters were on
    assert "rename_posters" not in n and "rename_artwork" not in n


def test_normalize_forward_map_enabled_when_only_artwork_on():
    n = _normalize_flow_config({"rename_artwork": {"enabled": True, "stop_on_error": False}})
    assert n["rename_assets"]["enabled"] is True


def test_normalize_keeps_explicit_rename_assets():
    n = _normalize_flow_config({"rename_assets": {"enabled": False, "stop_on_error": True}})
    assert n["rename_assets"] == {"enabled": False, "stop_on_error": True}


def test_a_started_run_answers_with_these_fields_and_no_others(client, test_db, monkeypatch):
    _set_include(test_db, ["posters", "logo"])
    _set_priority(test_db)
    calls = _capture(monkeypatch)

    # No dry_run in the body starts a real run
    answer = client.post("/api/posterflow/asset-rename", json={}).json()

    assert [call["config"]["dry_run"] for call in calls] == [False]
    job = test_db.query(Job).one()
    assert answer == {
        "jobs": [{"job_id": job.id, "type": "assets"}],
        "job_id": job.id,
        "status": "queued",
        "message": "Asset rename queued (posters, logo)",
    }


def test_a_run_with_nothing_to_rename_answers_with_these_fields_and_no_others(client, test_db, monkeypatch):
    _set_include(test_db, [])
    _capture(monkeypatch)

    answer = client.post("/api/posterflow/asset-rename", json={"dry_run": True}).json()

    assert answer == {"jobs": [], "job_id": None, "status": "noop", "message": "No asset types selected to rename"}
    assert test_db.query(Job).count() == 0
