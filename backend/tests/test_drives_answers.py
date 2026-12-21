"""What each poster drive route answers with, whole."""
import json
from datetime import datetime, timedelta, timezone

from core.job_queue import job_queue
from models.artwork_drive import ArtworkDrive
from models.drive import Drive
from models.job import JOB_STATUS_PENDING, JOB_TYPE_SYNC_ONE, Job
from models.poster import Poster
from models.schedule import Schedule
from models.setting import upsert_setting
from services.new_drives import SETTING_KEYS

SYNCED = datetime(2026, 2, 16, 12, 0, 0, tzinfo=timezone.utc)
RENAMED = datetime(2026, 2, 17, 8, 30, 0, tzinfo=timezone.utc)


def test_the_drive_list_answers_with_these_fields_and_no_others(client, test_db, tmp_path, monkeypatch):
    monkeypatch.setattr("api.drives.get_drive_descriptions", lambda: {"answers-cl": "Clean posters"})
    preset = Drive(name="CL One", display_name="CL One (4K)", drive_id="answers-cl", style_type="CL2K", subscribed=True, priority=5,
                   last_synced=SYNCED, last_rename_processed=RENAMED, sync_file_count=2, last_files_transferred=1)
    own = Drive(name="Own", drive_id="answers-own", style_type="Custom", is_custom=True, subscribed=True, sync_enabled=False,
                custom_path=str(tmp_path / "own"))
    test_db.add_all([
        preset, own,
        Poster(drive_id="answers-cl", file_name="a.jpg", file_path="/x/a.jpg", last_processed=RENAMED),
        Poster(drive_id="answers-cl", file_name="b.jpg", file_path="/x/b.jpg"),
    ])
    test_db.commit()
    assert client.get("/api/drives/").json() == [
        {
            "id": preset.id, "name": "CL One", "display_name": "CL One (4K)", "drive_id": "answers-cl", "style_type": "CL2K",
            "description": "Clean posters", "subscribed": True, "sync_enabled": True, "priority": 5, "custom_path": None,
            "is_custom": False, "is_deprecated": False, "last_synced": "2026-02-16T12:00:00Z", "last_rename_processed": "2026-02-17T08:30:00Z",
            "sync_file_count": 2, "last_files_transferred": 1, "poster_count": 2, "unprocessed_count": 1,
        },
        {
            "id": own.id, "name": "Own", "display_name": None, "drive_id": "answers-own", "style_type": "Custom",
            "description": None, "subscribed": True, "sync_enabled": False, "priority": 0, "custom_path": str(tmp_path / "own"),
            "is_custom": True, "is_deprecated": False, "last_synced": None, "last_rename_processed": None,
            "sync_file_count": 0, "last_files_transferred": 0, "poster_count": 0, "unprocessed_count": 0,
        },
    ]


def test_the_new_drive_list_answers_with_these_fields_and_no_others(client, test_db):
    flagged = (datetime.now(timezone.utc) - timedelta(hours=2)).replace(microsecond=0).isoformat()
    poster = Drive(name="New One", display_name="New One (CL)", drive_id="answers-new", style_type="CL2K")
    art = ArtworkDrive(name="New Art", drive_id="answers-new-art")
    test_db.add_all([poster, art])
    upsert_setting(test_db, SETTING_KEYS["poster"], json.dumps({"answers-new": {"added_at": flagged, "seen": False}}))
    upsert_setting(test_db, SETTING_KEYS["artwork"], json.dumps({"answers-new-art": {"added_at": flagged, "seen": True}}))
    test_db.commit()
    assert client.get("/api/drives/new").json() == {
        "poster": [{"id": poster.id, "drive_id": "answers-new", "name": "New One", "display_name": "New One (CL)", "style_type": "CL2K",
                    "added_at": flagged, "seen": False}],
        "artwork": [{"id": art.id, "drive_id": "answers-new-art", "name": "New Art", "display_name": None, "style_type": None,
                     "added_at": flagged, "seen": True}],
        "unseen_count": 1,
    }


def test_subscribing_answers_with_these_fields_and_no_others(client, test_db, monkeypatch):
    submitted = []
    monkeypatch.setattr(job_queue, "submit", lambda *a, **k: submitted.append(a))
    drive = Drive(name="Sub One", drive_id="answers-sub", style_type="MM2K", subscribed=False, last_synced=SYNCED, sync_file_count=3)
    local = Drive(name="Local One", drive_id="answers-local", style_type="Custom", is_custom=True, subscribed=False, sync_enabled=False)
    test_db.add_all([drive, local, Poster(drive_id="answers-sub", file_name="a.jpg", file_path="/x/a.jpg")])
    test_db.commit()

    assert client.post(f"/api/drives/{drive.id}/subscribe").json() == {
        "message": "Subscribed to Sub One",
        "drive": {
            "id": drive.id, "name": "Sub One", "display_name": None, "drive_id": "answers-sub", "style_type": "MM2K",
            "description": None, "subscribed": True, "sync_enabled": True, "priority": 0, "custom_path": None,
            "is_custom": False, "is_deprecated": False, "last_synced": "2026-02-16T12:00:00Z", "last_rename_processed": None,
            "sync_file_count": 3, "last_files_transferred": 0, "poster_count": 0, "unprocessed_count": 0,
        },
        "restored_to_priority": False,
        "added_to_priority": False,
        "scan_job_id": None,
    }
    assert submitted == []

    answer = client.post(f"/api/drives/{local.id}/subscribe", params={"add_to_priority": True}).json()
    job = test_db.query(Job).one()
    assert (job.job_type, job.target, job.status) == (JOB_TYPE_SYNC_ONE, "Local One", JOB_STATUS_PENDING)
    assert answer == {
        "message": "Subscribed to Local One",
        "drive": {
            "id": local.id, "name": "Local One", "display_name": None, "drive_id": "answers-local", "style_type": "Custom",
            "description": None, "subscribed": True, "sync_enabled": False, "priority": 0, "custom_path": None,
            "is_custom": True, "is_deprecated": False, "last_synced": None, "last_rename_processed": None,
            "sync_file_count": 0, "last_files_transferred": 0, "poster_count": 0, "unprocessed_count": 0,
        },
        "restored_to_priority": False,
        "added_to_priority": True,
        "scan_job_id": job.id,
    }
    assert len(submitted) == 1

    refused = client.post("/api/drives/99999/subscribe")
    assert (refused.status_code, refused.json()) == (404, {"detail": "Drive not found"})


def test_unsubscribing_answers_with_these_fields_and_no_others(client, test_db, tmp_path):
    folder = tmp_path / "kept"
    folder.mkdir()
    (folder / "a.jpg").write_bytes(b"x")
    drive = Drive(name="Unsub One", drive_id="answers-unsub", style_type="MM2K", subscribed=True, custom_path=str(folder),
                  last_synced=SYNCED, sync_file_count=1, last_files_transferred=1)
    test_db.add_all([drive, Poster(drive_id="answers-unsub", file_name="a.jpg", file_path=str(folder / "a.jpg"))])
    test_db.flush()
    upsert_setting(test_db, "poster_drive_priority", json.dumps({"drive_ids": [drive.id]}))
    test_db.commit()

    assert client.post(f"/api/drives/{drive.id}/unsubscribe").json() == {
        "message": "Unsubscribed from Unsub One",
        "drive": {
            "id": drive.id, "name": "Unsub One", "display_name": None, "drive_id": "answers-unsub", "style_type": "MM2K",
            "description": None, "subscribed": False, "sync_enabled": True, "priority": 0, "custom_path": str(folder),
            "is_custom": False, "is_deprecated": False, "last_synced": "2026-02-16T12:00:00Z", "last_rename_processed": None,
            "sync_file_count": 1, "last_files_transferred": 1, "poster_count": 0, "unprocessed_count": 0,
        },
        "removed_from_priority": True,
        "files_deleted": False,
        "poster_records_deleted": 0,
    }
    assert folder.exists()

    assert client.post(f"/api/drives/{drive.id}/unsubscribe", params={"delete_files": True}).json() == {
        "message": "Unsubscribed from Unsub One",
        "drive": {
            "id": drive.id, "name": "Unsub One", "display_name": None, "drive_id": "answers-unsub", "style_type": "MM2K",
            "description": None, "subscribed": False, "sync_enabled": True, "priority": 0, "custom_path": str(folder),
            "is_custom": False, "is_deprecated": False, "last_synced": None, "last_rename_processed": None,
            "sync_file_count": 0, "last_files_transferred": 0, "poster_count": 0, "unprocessed_count": 0,
        },
        "removed_from_priority": False,
        "files_deleted": True,
        "poster_records_deleted": 1,
    }
    assert not folder.exists()

    refused = client.post("/api/drives/99999/unsubscribe")
    assert (refused.status_code, refused.json()) == (404, {"detail": "Drive not found"})


def test_changing_a_drive_answers_with_the_drive_and_says_what_it_refuses(client, test_db):
    own = Drive(name="Own", drive_id="answers-own", style_type="Custom", is_custom=True, subscribed=True)
    preset = Drive(name="Preset", drive_id="answers-preset", style_type="MM2K", subscribed=True)
    test_db.add_all([own, preset, Poster(drive_id="answers-own", file_name="a.jpg", file_path="/x/a.jpg")])
    test_db.commit()

    changed = client.patch(f"/api/drives/{own.id}", json={
        "priority": 7, "custom_path": "/posters/own", "style_type": "CL2K", "subscribed": False, "sync_enabled": False, "drive_id": " moved-id ",
    })
    assert changed.json() == {
        "id": own.id, "name": "Own", "display_name": None, "drive_id": "moved-id", "style_type": "CL2K",
        "description": None, "subscribed": False, "sync_enabled": False, "priority": 7, "custom_path": "/posters/own",
        "is_custom": True, "is_deprecated": False, "last_synced": None, "last_rename_processed": None,
        "sync_file_count": 0, "last_files_transferred": 0, "poster_count": 0, "unprocessed_count": 0,
    }
    assert test_db.query(Poster).one().drive_id == "moved-id"

    for body, said in (
        ({"style_type": "CL2K"}, "Style type can only be changed for custom drives"),
        ({"subscribed": False}, "Sync inclusion can only be changed here for custom drives"),
        ({"drive_id": "other"}, "Google Drive ID can only be changed for custom drives"),
    ):
        refused = client.patch(f"/api/drives/{preset.id}", json=body)
        assert (refused.status_code, refused.json()) == (400, {"detail": said})
    refused = client.patch(f"/api/drives/{own.id}", json={"drive_id": "answers-preset"})
    assert (refused.status_code, refused.json()) == (400, {"detail": "Drive ID already exists"})
    refused = client.patch(f"/api/drives/{own.id}", json={"style_type": "XX2K"})
    assert refused.status_code == 422 and refused.json()["detail"][0]["loc"] == ["body", "style_type"]
    refused = client.patch("/api/drives/99999", json={"priority": 1})
    assert (refused.status_code, refused.json()) == (404, {"detail": "Drive not found"})


def test_adding_an_own_drive_answers_with_the_drive_and_says_what_it_refuses(client, test_db):
    made = client.post("/api/drives/custom", json={"name": "Mine", "drive_id": " mine-id ", "custom_path": "/posters/mine", "priority": 3,
                                                   "subscribed": False, "sync_enabled": False}).json()
    assert made == {
        "id": made["id"], "name": "Mine", "display_name": None, "drive_id": "mine-id", "style_type": "Custom",
        "description": None, "subscribed": False, "sync_enabled": False, "priority": 3, "custom_path": "/posters/mine",
        "is_custom": True, "is_deprecated": False, "last_synced": None, "last_rename_processed": None,
        "sync_file_count": 0, "last_files_transferred": 0, "poster_count": 0, "unprocessed_count": 0,
    }
    assert test_db.query(Drive).filter(Drive.id == made["id"]).one().drive_id == "mine-id"

    bare = client.post("/api/drives/custom", json={"name": "Bare"}).json()
    assert bare == {
        "id": bare["id"], "name": "Bare", "display_name": None, "drive_id": bare["drive_id"], "style_type": "Custom",
        "description": None, "subscribed": True, "sync_enabled": True, "priority": 0, "custom_path": None,
        "is_custom": True, "is_deprecated": False, "last_synced": None, "last_rename_processed": None,
        "sync_file_count": 0, "last_files_transferred": 0, "poster_count": 0, "unprocessed_count": 0,
    }
    assert bare["drive_id"].startswith("manual-")

    refused = client.post("/api/drives/custom", json={"name": "Again", "drive_id": "mine-id"})
    assert (refused.status_code, refused.json()) == (400, {"detail": "Drive ID already exists"})
    refused = client.post("/api/drives/custom", json={"name": "Styled", "style_type": "MM2K"})
    assert (refused.status_code, refused.json()) == (400, {"detail": "Custom drives must use Custom style"})
    refused = client.post("/api/drives/custom", json={})
    assert refused.status_code == 422 and refused.json()["detail"][0]["loc"] == ["body", "name"]


def test_deleting_a_drive_answers_with_these_fields_and_says_what_it_refuses(client, test_db, tmp_path):
    folder = tmp_path / "own"
    folder.mkdir()
    own = Drive(name="Own", drive_id="answers-own", style_type="Custom", is_custom=True, subscribed=True, custom_path=str(folder))
    preset = Drive(name="Preset", drive_id="answers-preset", style_type="MM2K", subscribed=True)
    test_db.add_all([own, preset])
    test_db.flush()
    test_db.add_all([
        Poster(drive_id="answers-own", file_name="a.jpg", file_path=str(folder / "a.jpg")),
        Poster(drive_id="answers-own", file_name="b.jpg", file_path=str(folder / "b.jpg")),
        Schedule(job_type="sync_one", name="Own nightly", drive_id=own.id, schedule_type="daily", schedule_value="03:00"),
    ])
    test_db.commit()

    refused = client.delete(f"/api/drives/{own.id}")
    assert (refused.status_code, refused.json()) == (400, {"detail": "Must pass confirm=true to delete drive"})
    refused = client.delete(f"/api/drives/{preset.id}", params={"confirm": True})
    assert (refused.status_code, refused.json()) == (
        400, {"detail": "Cannot delete active preset drives. Only custom or deprecated drives can be deleted."})
    refused = client.delete("/api/drives/99999", params={"confirm": True})
    assert (refused.status_code, refused.json()) == (404, {"detail": "Drive not found"})

    assert client.delete(f"/api/drives/{own.id}", params={"confirm": True, "delete_files": True}).json() == {
        "message": "Deleted Own",
        "poster_records_deleted": 2,
        "schedules_deleted": 1,
        "files_deleted": True,
    }
    assert not folder.exists()
    assert test_db.query(Schedule).count() == 0


def test_reloading_the_drive_list_answers_with_its_counts_or_with_what_went_wrong(client, test_db, monkeypatch):
    listed = {"drives": [{"name": "Listed A", "drive_id": "answers-a", "style_type": "CL2K"},
                         {"name": "Listed B", "drive_id": "answers-b", "style_type": "MM2K"}]}
    test_db.add_all([
        Drive(name="Old name", drive_id="answers-a", style_type="CL2K"),
        Drive(name="Dropped", drive_id="answers-dropped", style_type="MM2K"),
        Drive(name="Back", drive_id="answers-b", style_type="MM2K", is_deprecated=True),
    ])
    test_db.commit()
    monkeypatch.setattr("services.drive_loader.load_drives_data", lambda: listed)
    assert client.post("/api/drives/reload").json() == {
        "success": True,
        "added": 0,
        "updated": 2,
        "deprecated": 1,
        "reactivated": 1,
        "file_counts_updated": 3,
    }

    def no_list():
        raise RuntimeError("no drive list to read")

    monkeypatch.setattr("services.drive_loader.load_drives_data", no_list)
    assert client.post("/api/drives/reload").json() == {"success": False, "error": "no drive list to read"}


def test_recounting_the_drive_files_answers_with_these_fields_and_no_others(client, test_db, tmp_path):
    folder = tmp_path / "counted"
    folder.mkdir()
    (folder / "a.jpg").write_bytes(b"x")
    (folder / "b.png").write_bytes(b"x")
    (folder / "notes.txt").write_text("x")
    test_db.add_all([
        Drive(name="Counted", drive_id="answers-counted", style_type="MM2K", custom_path=str(folder)),
        Drive(name="No folder", drive_id="answers-none", style_type="MM2K", custom_path=str(tmp_path / "none")),
    ])
    test_db.commit()
    assert client.post("/api/drives/refresh-counts").json() == {"success": True, "drives_checked": 2, "total_files": 2}
