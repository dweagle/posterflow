"""What each artwork drive route answers with, whole."""
import json
from datetime import datetime, timezone

from core.job_queue import job_queue
from models.artwork import Artwork
from models.artwork_drive import ArtworkDrive
from models.job import JOB_STATUS_PENDING, JOB_TYPE_ARTWORK_SYNC, Job
from models.setting import get_setting, upsert_setting

SYNCED = datetime(2026, 2, 16, 12, 0, 0, tzinfo=timezone.utc)
RENAMED = datetime(2026, 2, 17, 8, 30, 0, tzinfo=timezone.utc)


def _art(drive_id, artwork_type, name):
    return Artwork(artwork_drive_id=drive_id, artwork_type=artwork_type, file_name=name, file_path=f"/x/{drive_id}/{artwork_type}/{name}")


def test_the_artwork_drive_list_answers_with_these_fields_and_no_others(client, test_db, tmp_path, monkeypatch):
    monkeypatch.setattr("api.artwork_drives.get_artwork_drive_descriptions", lambda: {"answers-art": "Logos and cards"})
    preset = ArtworkDrive(name="Art One", display_name="Art One (HD)", drive_id="answers-art", subscribed=True, priority=5, synced_types="card,logo",
                          last_synced=SYNCED, last_rename_processed=RENAMED, sync_file_count=4, last_files_transferred=1)
    own = ArtworkDrive(name="Own Art", drive_id="answers-own-art", is_custom=True, subscribed=True, sync_enabled=False,
                       custom_path=str(tmp_path / "own"))
    test_db.add_all([
        preset, own,
        _art("answers-art", "logo", "a.png"), _art("answers-art", "logo", "b.png"), _art("answers-art", "background", "c.jpg"),
        _art("answers-art", "squareart", "d.jpg"), _art("answers-art", "card", "e.jpg"),
    ])
    test_db.commit()
    assert client.get("/api/artwork-drives/").json() == [
        {
            "id": preset.id, "name": "Art One", "display_name": "Art One (HD)", "drive_id": "answers-art", "description": "Logos and cards",
            "subscribed": True, "sync_enabled": True, "priority": 5, "synced_types": ["logo", "card"], "custom_path": None,
            "is_custom": False, "is_deprecated": False, "last_synced": "2026-02-16T12:00:00Z", "last_rename_processed": "2026-02-17T08:30:00Z",
            "sync_file_count": 4, "last_files_transferred": 1, "artwork_count": 5, "logo_count": 2, "background_count": 1,
            "squareart_count": 1, "card_count": 1,
        },
        {
            "id": own.id, "name": "Own Art", "display_name": None, "drive_id": "answers-own-art", "description": None,
            "subscribed": True, "sync_enabled": False, "priority": 0, "synced_types": ["logo", "background", "squareart"],
            "custom_path": str(tmp_path / "own"), "is_custom": True, "is_deprecated": False, "last_synced": None, "last_rename_processed": None,
            "sync_file_count": 0, "last_files_transferred": 0, "artwork_count": 0, "logo_count": 0, "background_count": 0,
            "squareart_count": 0, "card_count": 0,
        },
    ]


def test_subscribing_to_an_artwork_drive_answers_with_these_fields_and_no_others(client, test_db, tmp_path, monkeypatch):
    submitted = []
    monkeypatch.setattr(job_queue, "submit", lambda *a, **k: submitted.append(a))
    folder = tmp_path / "art"
    (folder / "logos").mkdir(parents=True)
    (folder / "backgrounds").mkdir()
    (folder / "logos" / "a.png").write_bytes(b"x")
    (folder / "backgrounds" / "b.jpg").write_bytes(b"x")
    (folder / "backgrounds" / "c.jpg").write_bytes(b"x")
    drive = ArtworkDrive(name="Sub Art", drive_id="answers-sub-art", subscribed=False, custom_path=str(folder), last_synced=SYNCED, sync_file_count=3)
    local = ArtworkDrive(name="Local Art", drive_id="answers-local-art", is_custom=True, subscribed=False, sync_enabled=False)
    test_db.add_all([
        drive, local,
        _art("answers-sub-art", "logo", "a.png"), _art("answers-sub-art", "background", "b.jpg"), _art("answers-sub-art", "background", "c.jpg"),
    ])
    test_db.commit()

    assert client.post(f"/api/artwork-drives/{drive.id}/subscribe").json() == {
        "message": "Subscribed to Sub Art",
        "drive": {
            "id": drive.id, "name": "Sub Art", "display_name": None, "drive_id": "answers-sub-art", "description": None,
            "subscribed": True, "sync_enabled": True, "priority": 0, "synced_types": ["logo", "background", "squareart"],
            "custom_path": str(folder), "is_custom": False, "is_deprecated": False, "last_synced": "2026-02-16T12:00:00Z",
            "last_rename_processed": None, "sync_file_count": 3, "last_files_transferred": 0, "artwork_count": 0, "logo_count": 0,
            "background_count": 0, "squareart_count": 0, "card_count": 0,
        },
        "added_to_priority": False,
        "restored_to_priority": False,
        "scan_job_id": None,
        "removed_types": [],
        "files_deleted": 0,
        "records_deleted": 0,
    }
    assert submitted == []

    # picking fewer types removes the files and rows of the ones dropped
    assert client.post(f"/api/artwork-drives/{drive.id}/subscribe", json={"synced_types": ["card", "logo"]}).json() == {
        "message": "Subscribed to Sub Art",
        "drive": {
            "id": drive.id, "name": "Sub Art", "display_name": None, "drive_id": "answers-sub-art", "description": None,
            "subscribed": True, "sync_enabled": True, "priority": 0, "synced_types": ["logo", "card"],
            "custom_path": str(folder), "is_custom": False, "is_deprecated": False, "last_synced": "2026-02-16T12:00:00Z",
            "last_rename_processed": None, "sync_file_count": 1, "last_files_transferred": 0, "artwork_count": 0, "logo_count": 0,
            "background_count": 0, "squareart_count": 0, "card_count": 0,
        },
        "added_to_priority": False,
        "restored_to_priority": False,
        "scan_job_id": None,
        "removed_types": ["background", "squareart"],
        "files_deleted": 2,
        "records_deleted": 2,
    }
    assert not (folder / "backgrounds").exists() and (folder / "logos" / "a.png").exists()

    answer = client.post(f"/api/artwork-drives/{local.id}/subscribe", params={"add_to_priority": True}, json={"synced_types": None}).json()
    job = test_db.query(Job).one()
    assert (job.job_type, job.target, job.status) == (JOB_TYPE_ARTWORK_SYNC, "Local Art", JOB_STATUS_PENDING)
    assert answer == {
        "message": "Subscribed to Local Art",
        "drive": {
            "id": local.id, "name": "Local Art", "display_name": None, "drive_id": "answers-local-art", "description": None,
            "subscribed": True, "sync_enabled": False, "priority": 0, "synced_types": ["logo", "background", "squareart"],
            "custom_path": None, "is_custom": True, "is_deprecated": False, "last_synced": None,
            "last_rename_processed": None, "sync_file_count": 0, "last_files_transferred": 0, "artwork_count": 0, "logo_count": 0,
            "background_count": 0, "squareart_count": 0, "card_count": 0,
        },
        "added_to_priority": True,
        "restored_to_priority": False,
        "scan_job_id": job.id,
        "removed_types": [],
        "files_deleted": 0,
        "records_deleted": 0,
    }
    assert len(submitted) == 1

    refused = client.post(f"/api/artwork-drives/{drive.id}/subscribe", json={"synced_types": ["poster", "logo"]})
    assert (refused.status_code, refused.json()) == (400, {"detail": "Unknown artwork type(s): poster"})
    refused = client.post("/api/artwork-drives/99999/subscribe")
    assert (refused.status_code, refused.json()) == (404, {"detail": "Artwork drive not found"})


def test_unsubscribing_from_an_artwork_drive_answers_with_these_fields_and_no_others(client, test_db):
    drive = ArtworkDrive(name="Unsub Art", drive_id="answers-unsub-art", subscribed=True, synced_types="logo")
    test_db.add(drive)
    test_db.flush()
    upsert_setting(test_db, "artwork_drive_priority", json.dumps({"drive_ids": [drive.id]}))
    test_db.commit()

    assert client.post(f"/api/artwork-drives/{drive.id}/unsubscribe").json() == {
        "message": "Unsubscribed from Unsub Art",
        "drive": {
            "id": drive.id, "name": "Unsub Art", "display_name": None, "drive_id": "answers-unsub-art", "description": None,
            "subscribed": False, "sync_enabled": True, "priority": 0, "synced_types": ["logo"],
            "custom_path": None, "is_custom": False, "is_deprecated": False, "last_synced": None,
            "last_rename_processed": None, "sync_file_count": 0, "last_files_transferred": 0, "artwork_count": 0, "logo_count": 0,
            "background_count": 0, "squareart_count": 0, "card_count": 0,
        },
        "removed_from_priority": True,
    }
    assert client.post(f"/api/artwork-drives/{drive.id}/unsubscribe").json()["removed_from_priority"] is False

    refused = client.post("/api/artwork-drives/99999/unsubscribe")
    assert (refused.status_code, refused.json()) == (404, {"detail": "Artwork drive not found"})


def test_changing_an_artwork_drive_answers_with_the_drive_and_says_what_it_refuses(client, test_db):
    own = ArtworkDrive(name="Own Art", drive_id="answers-own-art", is_custom=True, subscribed=True)
    preset = ArtworkDrive(name="Preset Art", drive_id="answers-preset-art", subscribed=True)
    test_db.add_all([own, preset])
    test_db.commit()

    changed = client.patch(f"/api/artwork-drives/{own.id}", json={
        "priority": 7, "custom_path": "/artwork/own", "subscribed": False, "sync_enabled": False, "drive_id": " moved-art ",
        "synced_types": [" Card ", "logo"],
    })
    assert changed.json() == {
        "id": own.id, "name": "Own Art", "display_name": None, "drive_id": "moved-art", "description": None,
        "subscribed": False, "sync_enabled": False, "priority": 7, "synced_types": ["logo", "card"],
        "custom_path": "/artwork/own", "is_custom": True, "is_deprecated": False, "last_synced": None,
        "last_rename_processed": None, "sync_file_count": 0, "last_files_transferred": 0, "artwork_count": 0, "logo_count": 0,
        "background_count": 0, "squareart_count": 0, "card_count": 0,
    }

    for body, said in (
        ({"subscribed": False}, "Sync inclusion can only be changed here for custom drives"),
        ({"drive_id": "other"}, "Google Drive ID can only be changed for custom drives"),
        ({"synced_types": []}, "Select at least one artwork type"),
        ({"synced_types": ["poster", "banner"]}, "Unknown artwork type(s): banner, poster"),
    ):
        refused = client.patch(f"/api/artwork-drives/{preset.id}", json=body)
        assert (refused.status_code, refused.json()) == (400, {"detail": said})
    refused = client.patch(f"/api/artwork-drives/{own.id}", json={"drive_id": "answers-preset-art"})
    assert (refused.status_code, refused.json()) == (400, {"detail": "Drive ID already exists"})
    refused = client.patch("/api/artwork-drives/99999", json={"priority": 1})
    assert (refused.status_code, refused.json()) == (404, {"detail": "Artwork drive not found"})


def test_adding_an_own_artwork_drive_answers_with_the_drive_and_says_what_it_refuses(client, test_db):
    made = client.post("/api/artwork-drives/custom", json={"name": "Mine", "drive_id": " mine-art ", "custom_path": "/artwork/mine", "priority": 3,
                                                           "subscribed": False, "sync_enabled": False, "synced_types": ["card"]}).json()
    assert made == {
        "id": made["id"], "name": "Mine", "display_name": None, "drive_id": "mine-art", "description": None,
        "subscribed": False, "sync_enabled": False, "priority": 3, "synced_types": ["card"],
        "custom_path": "/artwork/mine", "is_custom": True, "is_deprecated": False, "last_synced": None,
        "last_rename_processed": None, "sync_file_count": 0, "last_files_transferred": 0, "artwork_count": 0, "logo_count": 0,
        "background_count": 0, "squareart_count": 0, "card_count": 0,
    }
    assert test_db.query(ArtworkDrive).filter(ArtworkDrive.id == made["id"]).one().synced_types == "card"

    bare = client.post("/api/artwork-drives/custom", json={"name": "Bare"}).json()
    assert bare == {
        "id": bare["id"], "name": "Bare", "display_name": None, "drive_id": bare["drive_id"], "description": None,
        "subscribed": True, "sync_enabled": True, "priority": 0, "synced_types": ["logo", "background", "squareart"],
        "custom_path": None, "is_custom": True, "is_deprecated": False, "last_synced": None,
        "last_rename_processed": None, "sync_file_count": 0, "last_files_transferred": 0, "artwork_count": 0, "logo_count": 0,
        "background_count": 0, "squareart_count": 0, "card_count": 0,
    }
    assert bare["drive_id"].startswith("manual-")

    refused = client.post("/api/artwork-drives/custom", json={"name": "Again", "drive_id": "mine-art"})
    assert (refused.status_code, refused.json()) == (400, {"detail": "Drive ID already exists"})
    refused = client.post("/api/artwork-drives/custom", json={"name": "Typed", "synced_types": ["poster"]})
    assert (refused.status_code, refused.json()) == (400, {"detail": "Unknown artwork type(s): poster"})
    refused = client.post("/api/artwork-drives/custom", json={})
    assert refused.status_code == 422 and refused.json()["detail"][0]["loc"] == ["body", "name"]


def test_deleting_an_artwork_drive_answers_with_these_fields_and_says_what_it_refuses(client, test_db, tmp_path):
    folder = tmp_path / "own"
    folder.mkdir()
    own = ArtworkDrive(name="Own Art", drive_id="answers-own-art", is_custom=True, subscribed=True, custom_path=str(folder))
    preset = ArtworkDrive(name="Preset Art", drive_id="answers-preset-art", subscribed=True)
    test_db.add_all([own, preset, _art("answers-own-art", "logo", "a.png"), _art("answers-own-art", "card", "b.jpg")])
    test_db.commit()

    refused = client.delete(f"/api/artwork-drives/{own.id}")
    assert (refused.status_code, refused.json()) == (400, {"detail": "Must pass confirm=true to delete artwork drive"})
    refused = client.delete(f"/api/artwork-drives/{preset.id}", params={"confirm": True})
    assert (refused.status_code, refused.json()) == (
        400, {"detail": "Cannot delete active preset artwork drives. Only custom or deprecated drives can be deleted."})
    refused = client.delete("/api/artwork-drives/99999", params={"confirm": True})
    assert (refused.status_code, refused.json()) == (404, {"detail": "Artwork drive not found"})

    assert client.delete(f"/api/artwork-drives/{own.id}", params={"confirm": True, "delete_files": True}).json() == {
        "message": "Deleted Own Art",
        "artwork_records_deleted": 2,
        "files_deleted": True,
    }
    assert not folder.exists()
    assert test_db.query(Artwork).count() == 0


def test_reloading_the_artwork_drive_list_answers_with_its_counts_or_with_what_went_wrong(client, test_db, monkeypatch):
    listed = {"drives": [{"name": "Listed A", "drive_id": "answers-art-a"}, {"name": "Listed B", "drive_id": "answers-art-b"}]}
    test_db.add_all([
        ArtworkDrive(name="Old name", drive_id="answers-art-a"),
        ArtworkDrive(name="Dropped", drive_id="answers-art-dropped"),
        ArtworkDrive(name="Back", drive_id="answers-art-b", is_deprecated=True),
    ])
    test_db.commit()
    monkeypatch.setattr("api.artwork_drives.load_artwork_drives_data", lambda: listed)
    assert client.post("/api/artwork-drives/reload").json() == {
        "success": True,
        "added": 0,
        "updated": 2,
        "deprecated": 1,
        "reactivated": 1,
        "file_counts_updated": 3,
    }

    def no_list():
        raise RuntimeError("no artwork drive list to read")

    monkeypatch.setattr("api.artwork_drives.load_artwork_drives_data", no_list)
    assert client.post("/api/artwork-drives/reload").json() == {"success": False, "error": "no artwork drive list to read"}


def test_recounting_the_artwork_files_answers_with_these_fields_and_no_others(client, test_db, tmp_path):
    folder = tmp_path / "counted"
    (folder / "logos").mkdir(parents=True)
    (folder / "logos" / "Movie (2020) {tmdb-1}.png").write_bytes(b"x")
    (folder / "logos" / "notes.txt").write_text("x")
    test_db.add_all([
        ArtworkDrive(name="Counted", drive_id="answers-counted-art", custom_path=str(folder)),
        ArtworkDrive(name="No folder", drive_id="answers-none-art", custom_path=str(tmp_path / "none")),
    ])
    test_db.commit()
    assert client.post("/api/artwork-drives/refresh-counts").json() == {"success": True, "drives_checked": 2, "total_files": 1}


def test_starting_an_artwork_sync_answers_with_its_job_and_says_what_it_refuses(client, test_db, monkeypatch):
    submitted = []
    monkeypatch.setattr(job_queue, "submit", lambda *a, **k: submitted.append(a))

    refused = client.post("/api/artwork-drives/sync-all")
    assert (refused.status_code, refused.json()) == (400, {"detail": "No subscribed artwork drives found"})
    one = ArtworkDrive(name="Sync Art", drive_id="answers-sync-art", subscribed=True)
    other = ArtworkDrive(name="Other Art", drive_id="answers-other-art", subscribed=True)
    idle = ArtworkDrive(name="Idle Art", drive_id="answers-idle-art", subscribed=False)
    test_db.add_all([one, other, idle])
    test_db.commit()

    answer = client.post(f"/api/artwork-drives/{one.id}/sync").json()
    assert answer == {"job_id": answer["job_id"], "message": "Sync started for Sync Art"}
    job = test_db.query(Job).filter(Job.id == answer["job_id"]).one()
    assert (job.job_type, job.target, job.status) == (JOB_TYPE_ARTWORK_SYNC, "Sync Art", JOB_STATUS_PENDING)

    answer = client.post("/api/artwork-drives/sync-all").json()
    assert answer == {"job_id": answer["job_id"], "message": "Sync started for 2 artwork drives"}
    assert test_db.query(Job).filter(Job.id == answer["job_id"]).one().job_type == JOB_TYPE_ARTWORK_SYNC
    assert len(submitted) == 2

    refused = client.post(f"/api/artwork-drives/{idle.id}/sync")
    assert (refused.status_code, refused.json()) == (400, {"detail": "Artwork drive not subscribed"})
    refused = client.post("/api/artwork-drives/99999/sync")
    assert (refused.status_code, refused.json()) == (404, {"detail": "Artwork drive not found"})


def test_the_artwork_priority_order_answers_with_these_fields_and_no_others(client, test_db):
    assert client.get("/api/artwork-drives/priority").json() == {"drive_ids": []}

    assert client.post("/api/artwork-drives/priority", json={"drive_ids": [3, 1, 2]}).json() == {"success": True}
    assert client.get("/api/artwork-drives/priority").json() == {"drive_ids": [3, 1, 2]}
    assert json.loads(get_setting(test_db, "artwork_drive_priority").value) == {"drive_ids": [3, 1, 2]}

    refused = client.post("/api/artwork-drives/priority", json={"drive_ids": "all"})
    assert refused.status_code == 422 and refused.json()["detail"][0]["loc"] == ["body", "drive_ids"]

    upsert_setting(test_db, "artwork_drive_priority", "{not json")
    test_db.commit()
    assert client.get("/api/artwork-drives/priority").json() == {"drive_ids": []}
