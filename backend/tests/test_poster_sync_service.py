from types import SimpleNamespace

import pytest

from models.drive import Drive
from models.job import Job
from models.poster import Poster
from services.poster_sync import PosterSyncService
from core.config import settings


def test_sync_drive_returns_error_for_missing_drive(test_db, monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "config_dir", tmp_path / "config")
    monkeypatch.setattr(settings, "gdrive_dir", tmp_path / "posters")

    service = PosterSyncService(test_db)

    result = service.sync_drive(drive_id=999999, job_id=1)

    assert result["success"] is False
    assert result["error"] == "Drive not found"


def test_sync_drive_returns_error_for_unsubscribed_drive(test_db, monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "config_dir", tmp_path / "config")
    monkeypatch.setattr(settings, "gdrive_dir", tmp_path / "posters")

    drive = Drive(
        name="Unsubscribed",
        drive_id="sync-unsub-1",
        style_type="CL2K",
        subscribed=False,
    )
    test_db.add(drive)
    test_db.commit()
    test_db.refresh(drive)

    service = PosterSyncService(test_db)
    result = service.sync_drive(drive_id=drive.id, job_id=1)

    assert result["success"] is False
    assert result["error"] == "Drive not subscribed"


def test_sync_drive_returns_error_for_missing_job(test_db, monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "config_dir", tmp_path / "config")
    monkeypatch.setattr(settings, "gdrive_dir", tmp_path / "posters")

    drive = Drive(
        name="Subscribed",
        drive_id="sync-sub-1",
        style_type="MM2K",
        subscribed=True,
    )
    test_db.add(drive)
    test_db.commit()
    test_db.refresh(drive)

    service = PosterSyncService(test_db)
    result = service.sync_drive(drive_id=drive.id, job_id=999999)

    assert result["success"] is False
    assert result["error"] == "Job not found"


def test_sync_drive_completes_with_mocked_rclone_success(test_db, monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "config_dir", tmp_path / "config")
    monkeypatch.setattr(settings, "gdrive_dir", tmp_path / "posters")

    drive = Drive(
        name="Subscribed",
        drive_id="sync-sub-2",
        style_type="MM2K",
        subscribed=True,
    )
    job = Job(
        job_type="sync_one", target="Subscribed",
        status="pending",
        progress=0,
        message="queued",
    )
    test_db.add(drive)
    test_db.add(job)
    test_db.commit()
    test_db.refresh(drive)
    test_db.refresh(job)

    service = PosterSyncService(test_db)
    monkeypatch.setattr(
        service.rclone,
        "sync_folder",
        lambda drive_id, local_path, drive_name=None, progress_callback=None, exclude_dirs=None: {
            "success": True,
            "files_transferred": 0,
        },
    )

    result = service.sync_drive(drive_id=drive.id, job_id=job.id)

    assert result == {"success": True, "added": 0, "updated": 0, "deleted": 0}

    test_db.refresh(job)
    assert job.status == "completed"
    assert job.progress == 100
    assert job.message == "No posters synced"


# ---------------------------------------------------------------------------
# Poster DB tracking — new files create Poster records (added counter)
# ---------------------------------------------------------------------------

def _make_drive_and_job(test_db, drive_id="sync-track-1", name="TrackDrive", style="MM2K"):
    drive = Drive(name=name, drive_id=drive_id, style_type=style, subscribed=True)
    job = Job(job_type="sync_one", target=name, status="pending", progress=0, message="queued")
    test_db.add(drive)
    test_db.add(job)
    test_db.commit()
    test_db.refresh(drive)
    test_db.refresh(job)
    return drive, job


def test_sync_creates_poster_records_for_new_files(test_db, monkeypatch, tmp_path):
    """After sync, each image file on disk must have a corresponding Poster DB record."""
    monkeypatch.setattr(settings, "config_dir", tmp_path / "config")
    local_dir = tmp_path / "posters" / "MM2K" / "TrackDrive"
    local_dir.mkdir(parents=True)
    monkeypatch.setattr(settings, "gdrive_dir", tmp_path / "posters")

    drive, job = _make_drive_and_job(test_db, drive_id="sync-track-2")

    # Pre-create two poster files on disk
    (local_dir / "poster_one.jpg").write_bytes(b"img1")
    (local_dir / "poster_two.jpg").write_bytes(b"img2")

    service = PosterSyncService(test_db)
    monkeypatch.setattr(
        service.rclone,
        "sync_folder",
        lambda drive_id, local_path, drive_name=None, progress_callback=None, exclude_dirs=None: {
            "success": True,
            "files_transferred": 2,
        },
    )

    result = service.sync_drive(drive_id=drive.id, job_id=job.id)

    assert result["success"] is True
    assert result["added"] == 2
    assert result["updated"] == 0
    assert result["deleted"] == 0

    posters = test_db.query(Poster).filter(Poster.drive_id == drive.drive_id).all()
    assert len(posters) == 2
    names = {p.file_name for p in posters}
    assert names == {"poster_one.jpg", "poster_two.jpg"}


def test_sync_updates_poster_record_when_file_changes(test_db, monkeypatch, tmp_path):
    """A file whose mtime has changed since last sync is counted as updated."""
    monkeypatch.setattr(settings, "config_dir", tmp_path / "config")
    local_dir = tmp_path / "posters" / "MM2K" / "TrackDrive2"
    local_dir.mkdir(parents=True)
    monkeypatch.setattr(settings, "gdrive_dir", tmp_path / "posters")

    drive, job = _make_drive_and_job(
        test_db, drive_id="sync-track-3", name="TrackDrive2"
    )

    poster_path = local_dir / "poster.jpg"
    poster_path.write_bytes(b"original")

    # Seed an existing Poster record with an old mtime so it looks stale
    old_poster = Poster(
        drive_id=drive.drive_id,
        file_name="poster.jpg",
        file_path=str(poster_path),
        file_size=8,
        file_mtime=0.0,  # very old mtime → will differ from disk value
    )
    test_db.add(old_poster)
    test_db.commit()

    service = PosterSyncService(test_db)
    monkeypatch.setattr(
        service.rclone,
        "sync_folder",
        lambda drive_id, local_path, drive_name=None, progress_callback=None, exclude_dirs=None: {
            "success": True,
            "files_transferred": 1,
        },
    )

    result = service.sync_drive(drive_id=drive.id, job_id=job.id)

    assert result["success"] is True
    assert result["updated"] == 1
    assert result["added"] == 0


def test_sync_removes_db_records_for_deleted_files(test_db, monkeypatch, tmp_path):
    """Post-sync phase 3 self-heal: orphaned DB records (file in DB but gone from disk
    after rclone) are counted as 'deleted' in the returned result."""
    monkeypatch.setattr(settings, "config_dir", tmp_path / "config")
    local_dir = tmp_path / "posters" / "MM2K" / "TrackDrive3"
    local_dir.mkdir(parents=True)
    monkeypatch.setattr(settings, "gdrive_dir", tmp_path / "posters")

    drive, job = _make_drive_and_job(
        test_db, drive_id="sync-track-4", name="TrackDrive3"
    )

    # File exists on disk AND in DB before sync — so pre-sync cleanup leaves it alone
    existing_path = local_dir / "existing.jpg"
    existing_path.write_bytes(b"exists")

    existing_stat = existing_path.stat()
    existing_poster = Poster(
        drive_id=drive.drive_id,
        file_name="existing.jpg",
        file_path=str(existing_path),
        file_size=existing_stat.st_size,
        file_mtime=existing_stat.st_mtime,
    )
    test_db.add(existing_poster)
    test_db.commit()

    def _fake_sync_deletes_file(drive_id, local_path, drive_name=None, progress_callback=None, exclude_dirs=None):
        # Simulate rclone removing the file (e.g., it was deleted from the remote)
        existing_path.unlink()
        return {"success": True, "files_transferred": 1}

    service = PosterSyncService(test_db)
    monkeypatch.setattr(service.rclone, "sync_folder", _fake_sync_deletes_file)

    result = service.sync_drive(drive_id=drive.id, job_id=job.id)

    assert result["success"] is True
    assert result["deleted"] == 1

    remaining = test_db.query(Poster).filter(
        Poster.drive_id == drive.drive_id,
        Poster.file_name == "existing.jpg",
    ).first()
    assert remaining is None, "Orphaned poster record should have been removed"


def test_sync_pre_cleanup_removes_stale_db_records_before_rclone(test_db, monkeypatch, tmp_path):
    """Pre-sync cleanup: stale DB records for files missing from disk are removed
    before rclone runs, so they come back as 'added' (not 'unchanged') if re-downloaded."""
    monkeypatch.setattr(settings, "config_dir", tmp_path / "config")
    local_dir = tmp_path / "posters" / "MM2K" / "TrackDrive4"
    local_dir.mkdir(parents=True)
    monkeypatch.setattr(settings, "gdrive_dir", tmp_path / "posters")

    drive, job = _make_drive_and_job(
        test_db, drive_id="sync-track-5", name="TrackDrive4"
    )

    # Seed a DB record for a file that is NOT on disk (simulates a previously-synced
    # file that has since been deleted locally)
    stale_path = local_dir / "stale.jpg"
    stale = Poster(
        drive_id=drive.drive_id,
        file_name="stale.jpg",
        file_path=str(stale_path),
        file_size=50,
        file_mtime=1.0,
    )
    test_db.add(stale)
    test_db.commit()

    # Rclone "re-downloads" the file — write it before service runs
    def _fake_sync(drive_id, local_path, drive_name=None, progress_callback=None, exclude_dirs=None):
        stale_path.write_bytes(b"re-downloaded")
        return {"success": True, "files_transferred": 1}

    service = PosterSyncService(test_db)
    monkeypatch.setattr(service.rclone, "sync_folder", _fake_sync)

    result = service.sync_drive(drive_id=drive.id, job_id=job.id)

    assert result["success"] is True
    # The file was re-created, so it should be counted as added (not updated),
    # because the stale record was deleted during pre-sync cleanup.
    assert result["added"] == 1


def test_sync_local_only_drive_finds_new_files_without_rclone(test_db, monkeypatch, tmp_path):
    """Regression: on a local-only drive (sync_enabled=False, rclone skipped so
    files_transferred is always 0), a manually-added file must still be indexed.
    The old 'no changes detected' shortcut only sampled existing DB records, so
    new files were missed by the single-drive sync while the workflow found them."""
    monkeypatch.setattr(settings, "config_dir", tmp_path / "config")
    # Custom drives are stored under Custom/<name> (see Drive.get_local_path)
    local_dir = tmp_path / "posters" / "Custom" / "LocalDrive"
    local_dir.mkdir(parents=True)
    monkeypatch.setattr(settings, "gdrive_dir", tmp_path / "posters")

    drive = Drive(
        name="LocalDrive",
        drive_id="sync-local-1",
        style_type="MM2K",
        subscribed=True,
        sync_enabled=False,
        is_custom=True,
    )
    job = Job(job_type="sync_one", target="LocalDrive", status="pending", progress=0, message="queued")
    test_db.add(drive)
    test_db.add(job)
    test_db.commit()
    test_db.refresh(drive)
    test_db.refresh(job)

    # An already-indexed file with a matching mtime so the sample check sees "no change"
    existing_path = local_dir / "existing.jpg"
    existing_path.write_bytes(b"exists")
    existing_stat = existing_path.stat()
    test_db.add(Poster(
        drive_id=drive.drive_id,
        file_name="existing.jpg",
        file_path=str(existing_path),
        file_size=existing_stat.st_size,
        file_mtime=existing_stat.st_mtime,
    ))
    test_db.commit()

    # A brand-new file dropped into the folder manually (not in the DB, no rclone)
    (local_dir / "brand_new.jpg").write_bytes(b"new")

    service = PosterSyncService(test_db)
    result = service.sync_drive(drive_id=drive.id, job_id=job.id)

    assert result["success"] is True
    assert result["added"] == 1

    names = {
        p.file_name
        for p in test_db.query(Poster).filter(Poster.drive_id == drive.drive_id).all()
    }
    assert names == {"existing.jpg", "brand_new.jpg"}



# ---------------------------------------------------------------------------
# Characterization: self-healing fast path (single-drive) + batch method.
# Pinned before the sync-engine merge so the shared engine can't drift.
# ---------------------------------------------------------------------------

from datetime import datetime, timezone  # noqa: E402


def test_sync_fast_path_skips_db_update_when_nothing_changed(test_db, monkeypatch, tmp_path):
    """rclone transfers 0 files, the DB already has rows, and a sampled file still matches
    disk (mtime) → the fast path returns 'No changes detected' and never touches the row."""
    monkeypatch.setattr(settings, "config_dir", tmp_path / "config")
    local_dir = tmp_path / "posters" / "MM2K" / "FastPath"
    local_dir.mkdir(parents=True)
    monkeypatch.setattr(settings, "gdrive_dir", tmp_path / "posters")

    drive, job = _make_drive_and_job(test_db, drive_id="sync-fast-1", name="FastPath")
    drive.sync_enabled = True
    test_db.commit()

    poster_path = local_dir / "poster.jpg"
    poster_path.write_bytes(b"stable")
    st = poster_path.stat()
    stamp = datetime(2020, 1, 1, tzinfo=timezone.utc)
    p = Poster(drive_id=drive.drive_id, file_name="poster.jpg", file_path=str(poster_path),
               file_size=st.st_size, file_mtime=st.st_mtime, last_processed=stamp)
    test_db.add(p)
    test_db.commit()

    service = PosterSyncService(test_db)
    monkeypatch.setattr(service.rclone, "sync_folder",
        lambda drive_id, local_path, drive_name=None, progress_callback=None, exclude_dirs=None: {"success": True, "files_transferred": 0})

    result = service.sync_drive(drive_id=drive.id, job_id=job.id)

    assert result == {"success": True, "added": 0, "updated": 0, "deleted": 0}
    test_db.refresh(job)
    assert job.message == "No changes detected"
    # The fast path must not reprocess the row.
    test_db.refresh(p)
    assert p.last_processed == stamp


def test_sync_multiple_drives_adds_new_files_across_drives(test_db, monkeypatch, tmp_path):
    """The batch engine scans each drive and inserts Poster rows for new files, aggregating
    the added/deleted counts and drives_synced."""
    monkeypatch.setattr(settings, "config_dir", tmp_path / "config")
    monkeypatch.setattr(settings, "gdrive_dir", tmp_path / "posters")

    d1, _ = _make_drive_and_job(test_db, drive_id="batch-1", name="BatchA")
    d2, _ = _make_drive_and_job(test_db, drive_id="batch-2", name="BatchB")
    job = Job(job_type="sync_all", status="pending", progress=0, message="queued")
    test_db.add(job)
    test_db.commit()
    test_db.refresh(job)

    dir1 = tmp_path / "posters" / "MM2K" / "BatchA"
    dir1.mkdir(parents=True)
    dir2 = tmp_path / "posters" / "MM2K" / "BatchB"
    dir2.mkdir(parents=True)
    (dir1 / "a1.jpg").write_bytes(b"a1")
    (dir2 / "b1.jpg").write_bytes(b"b1")
    (dir2 / "b2.jpg").write_bytes(b"b2")

    service = PosterSyncService(test_db)

    def _fake_batch(tasks, max_workers=1, progress_callback=None):
        return {t["result_key"]: {"success": True, "files_transferred": 1} for t in tasks}

    monkeypatch.setattr(service.rclone, "sync_multiple_folders", _fake_batch)

    result = service.sync_multiple_drives([d1.id, d2.id], job_id=job.id)

    assert result["success"] is True
    assert result["drives_synced"] == 2
    assert result["added"] == 3
    assert result["deleted"] == 0
    assert test_db.query(Poster).filter(Poster.drive_id == d1.drive_id).count() == 1
    assert test_db.query(Poster).filter(Poster.drive_id == d2.drive_id).count() == 2


def test_sync_multiple_drives_self_heals_orphaned_records(test_db, monkeypatch, tmp_path):
    """A file present at pre-sync but removed DURING the rclone sync is cleaned from the DB by
    the batch engine's post-scan self-heal (deleted count)."""
    monkeypatch.setattr(settings, "config_dir", tmp_path / "config")
    monkeypatch.setattr(settings, "gdrive_dir", tmp_path / "posters")

    drive, _ = _make_drive_and_job(test_db, drive_id="batch-heal-1", name="BatchHeal")
    drive.sync_enabled = True  # remote drive, so the rclone batch mock runs
    job = Job(job_type="sync_all", status="pending", progress=0, message="queued")
    test_db.add(job)
    test_db.commit()
    test_db.refresh(job)

    d = tmp_path / "posters" / "MM2K" / "BatchHeal"
    d.mkdir(parents=True)
    keep = d / "keep.jpg"
    keep.write_bytes(b"keep")
    kst = keep.stat()
    gone = d / "gone.jpg"
    gone.write_bytes(b"gone")
    gst = gone.stat()
    test_db.add(Poster(drive_id=drive.drive_id, file_name="keep.jpg", file_path=str(keep),
                       file_size=kst.st_size, file_mtime=kst.st_mtime))
    test_db.add(Poster(drive_id=drive.drive_id, file_name="gone.jpg", file_path=str(gone),
                       file_size=gst.st_size, file_mtime=gst.st_mtime))
    test_db.commit()

    service = PosterSyncService(test_db)

    def _fake_batch(tasks, max_workers=1, progress_callback=None):
        gone.unlink()  # rclone removed it during the sync
        return {t["result_key"]: {"success": True, "files_transferred": 0} for t in tasks}

    monkeypatch.setattr(service.rclone, "sync_multiple_folders", _fake_batch)

    result = service.sync_multiple_drives([drive.id], job_id=job.id)

    assert result["success"] is True
    assert result["deleted"] == 1
    remaining = {p.file_name for p in test_db.query(Poster).filter(Poster.drive_id == drive.drive_id).all()}
    assert remaining == {"keep.jpg"}


def _two_remote_drives_and_job(test_db, monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "config_dir", tmp_path / "config")
    monkeypatch.setattr(settings, "gdrive_dir", tmp_path / "posters")
    ok, _ = _make_drive_and_job(test_db, drive_id="batch-ok", name="BatchOk")
    bad, _ = _make_drive_and_job(test_db, drive_id="batch-bad", name="BatchBad")
    ok.sync_enabled = bad.sync_enabled = True
    job = Job(job_type="sync_all", status="pending", progress=0, message="queued")
    test_db.add(job)
    test_db.commit()
    test_db.refresh(job)
    ok_dir = tmp_path / "posters" / "MM2K" / "BatchOk"
    ok_dir.mkdir(parents=True)
    (ok_dir / "a1.jpg").write_bytes(b"a1")
    return ok, bad, job


def test_sync_multiple_drives_fails_the_job_when_a_drive_fails(test_db, monkeypatch, tmp_path):
    """Runs the real rclone batch over a faked sync_folder, so the result shape is the real one."""
    ok, bad, job = _two_remote_drives_and_job(test_db, monkeypatch, tmp_path)
    service = PosterSyncService(test_db)

    def _fake_sync_folder(drive_id, local_path, drive_name=None, progress_callback=None, exclude_dirs=None):
        if drive_id == "batch-bad":
            return {"success": False, "files_transferred": 0, "error": "Failed to sync: boom"}
        return {"success": True, "files_transferred": 1}

    monkeypatch.setattr(service.rclone, "sync_folder", _fake_sync_folder)

    result = service.sync_multiple_drives([ok.id, bad.id], job_id=job.id)

    assert result["success"] is False
    assert result["error"] == "Sync failed for BatchBad"
    assert result["added"] == 1
    test_db.refresh(job)
    assert job.status == "failed"
    assert test_db.query(Poster).filter(Poster.drive_id == ok.drive_id).count() == 1
    test_db.refresh(ok)
    assert ok.last_files_transferred == 1


def test_sync_multiple_drives_reports_refused_credentials_once(test_db, monkeypatch, tmp_path):
    ok, bad, job = _two_remote_drives_and_job(test_db, monkeypatch, tmp_path)
    service = PosterSyncService(test_db)
    calls = []

    def _fake_sync_folder(drive_id, local_path, drive_name=None, progress_callback=None, exclude_dirs=None):
        calls.append(drive_id)
        return {"success": False, "files_transferred": 0, "error": "Google rejected the token", "auth_failed": True}

    monkeypatch.setattr(service.rclone, "sync_folder", _fake_sync_folder)

    result = service.sync_multiple_drives([ok.id, bad.id], job_id=job.id)

    assert calls == ["batch-ok"]
    assert result["success"] is False
    assert result["error"] == "Google rejected the token"
    test_db.refresh(job)
    assert (job.status, job.error) == ("failed", "Google rejected the token")
    assert test_db.query(Poster).count() == 0


def test_sync_drive_shows_the_credential_problem_on_the_job(test_db, monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "config_dir", tmp_path / "config")
    monkeypatch.setattr(settings, "gdrive_dir", tmp_path / "posters")
    drive, job = _make_drive_and_job(test_db, drive_id="single-auth", name="SingleAuth")
    drive.sync_enabled = True
    test_db.commit()
    service = PosterSyncService(test_db)
    monkeypatch.setattr(
        service.rclone, "sync_folder",
        lambda drive_id, local_path, drive_name=None, progress_callback=None, exclude_dirs=None:
            {"success": False, "files_transferred": 0, "error": "Google rejected the token", "auth_failed": True})

    result = service.sync_drive(drive_id=drive.id, job_id=job.id)

    assert result == {"success": False, "error": "Google rejected the token"}
    test_db.refresh(job)
    assert job.error == "Google rejected the token"


# ---------------------------------------------------------------------------
# Reconciled drift: single-drive sync now matches the batch path.
# ---------------------------------------------------------------------------


def test_sync_single_initial_metadata_fill_does_not_reprocess(test_db, monkeypatch, tmp_path):
    """A legacy row with NULL file_mtime gets its metadata filled but is NOT marked stale
    (last_processed preserved, not counted as 'updated') — matching the batch path."""
    monkeypatch.setattr(settings, "config_dir", tmp_path / "config")
    local_dir = tmp_path / "posters" / "MM2K" / "MetaFill"
    local_dir.mkdir(parents=True)
    monkeypatch.setattr(settings, "gdrive_dir", tmp_path / "posters")

    drive, job = _make_drive_and_job(test_db, drive_id="sync-meta-1", name="MetaFill")
    drive.sync_enabled = True
    test_db.commit()

    poster_path = local_dir / "p.jpg"
    poster_path.write_bytes(b"data")
    st = poster_path.stat()
    stamp = datetime(2020, 1, 1, tzinfo=timezone.utc)
    p = Poster(drive_id=drive.drive_id, file_name="p.jpg", file_path=str(poster_path),
               file_size=st.st_size, file_mtime=None, last_processed=stamp)  # NULL mtime = legacy row
    test_db.add(p)
    test_db.commit()

    service = PosterSyncService(test_db)
    monkeypatch.setattr(service.rclone, "sync_folder",
        lambda drive_id, local_path, drive_name=None, progress_callback=None, exclude_dirs=None: {"success": True, "files_transferred": 0})

    result = service.sync_drive(drive.id, job.id)

    assert result["updated"] == 0  # metadata fill is not a real update
    test_db.refresh(p)
    assert p.file_mtime is not None       # mtime got populated
    assert p.last_processed == stamp       # NOT reset → renamer won't needlessly reprocess


def test_sync_single_manual_drive_skips_rclone(test_db, monkeypatch, tmp_path):
    """Single-syncing a manual/local custom drive (drive_id 'manual-…') must skip rclone and
    just scan local files — previously the skip only existed on the batch path."""
    monkeypatch.setattr(settings, "config_dir", tmp_path / "config")
    monkeypatch.setattr(settings, "gdrive_dir", tmp_path / "posters")

    folder = tmp_path / "manual"
    folder.mkdir()
    (folder / "local.jpg").write_bytes(b"x")

    drive = Drive(name="ManualDrive", drive_id="manual-xyz", style_type="Custom",
                  subscribed=True, sync_enabled=True, is_custom=True, custom_path=str(folder))
    job = Job(job_type="sync_one", target="ManualDrive", status="pending", progress=0, message="q")
    test_db.add(drive)
    test_db.add(job)
    test_db.commit()
    test_db.refresh(drive)
    test_db.refresh(job)

    service = PosterSyncService(test_db)

    def _boom(*args, **kwargs):
        raise AssertionError("rclone.sync_folder must not be called for a manual/local drive")

    monkeypatch.setattr(service.rclone, "sync_folder", _boom)

    result = service.sync_drive(drive.id, job.id)

    assert result["success"] is True
    assert result["added"] == 1
    assert test_db.query(Poster).filter(Poster.drive_id == "manual-xyz").count() == 1


def test_disk_keys_lists_top_level_images_only(test_db, tmp_path):
    folder = tmp_path / "drive"
    (folder / "nested").mkdir(parents=True)
    (folder / "Movie (2020).jpg").write_bytes(b"i")
    (folder / "Show (2021).PNG").write_bytes(b"i")
    (folder / "notes.txt").write_bytes(b"t")
    (folder / "nested" / "deep.jpg").write_bytes(b"i")

    service = PosterSyncService(test_db)
    assert service._disk_keys(folder) == {"Movie (2020).jpg", "Show (2021).PNG"}
    assert service._disk_keys(tmp_path / "missing") == set()


def test_disk_keys_returns_none_when_folder_cannot_be_read(test_db, monkeypatch, tmp_path):
    folder = tmp_path / "drive"
    folder.mkdir()

    def _io_error(path):
        raise OSError(5, "Input/output error", str(path))

    monkeypatch.setattr("services.poster_sync.os.scandir", _io_error)
    assert PosterSyncService(test_db)._disk_keys(folder) is None


def test_pre_sync_cleanup_keeps_rows_when_the_folder_scan_fails(test_db, monkeypatch, tmp_path):
    """A soft NFS mount can fail a listing part way through. That must read as 'unknown',
    not 'folder is empty', or the cleanup would drop every row for the drive."""
    folder = tmp_path / "drive"
    folder.mkdir()
    drive, _ = _make_drive_and_job(test_db, drive_id="scan-fail-1", name="ScanFail")
    test_db.add(Poster(drive_id=drive.drive_id, file_name="kept.jpg", file_path=str(folder / "kept.jpg"), file_size=1, file_mtime=1.0))
    test_db.commit()

    failing = PosterSyncService(test_db)
    monkeypatch.setattr(failing, "_disk_keys", lambda folder, drive=None: None)
    assert failing._pre_sync_cleanup(folder, drive, drive.drive_id, drive.name) is None
    assert test_db.query(Poster).filter(Poster.drive_id == drive.drive_id).count() == 1

    # A real (empty) listing still removes the stale row and reports what it saw on disk.
    assert PosterSyncService(test_db)._pre_sync_cleanup(folder, drive, drive.drive_id, drive.name) == 0
    assert test_db.query(Poster).filter(Poster.drive_id == drive.drive_id).count() == 0


def test_sync_multiple_drives_names_each_drive_while_preparing(test_db, monkeypatch, tmp_path):
    """The preparing phase reports which folder it is listing, so a slow share shows as a
    moving counter in the job message instead of a frozen bar."""
    monkeypatch.setattr(settings, "config_dir", tmp_path / "config")
    monkeypatch.setattr(settings, "gdrive_dir", tmp_path / "posters")

    d1, _ = _make_drive_and_job(test_db, drive_id="prep-1", name="PrepA")
    d2, _ = _make_drive_and_job(test_db, drive_id="prep-2", name="PrepB")
    job = Job(job_type="sync_all", status="pending", progress=0, message="queued")
    test_db.add(job)
    test_db.commit()
    test_db.refresh(job)
    for name in ("PrepA", "PrepB"):
        (tmp_path / "posters" / "MM2K" / name).mkdir(parents=True)

    service = PosterSyncService(test_db)
    monkeypatch.setattr(service.rclone, "sync_multiple_folders",
        lambda tasks, max_workers=1, progress_callback=None: {t["result_key"]: {"success": True, "files_transferred": 0} for t in tasks})

    messages = []
    result = service.sync_multiple_drives([d1.id, d2.id], job_id=job.id,
        progress_callback=lambda phase, current, total, message: messages.append((phase, message)))

    assert result["success"] is True
    assert [m for p, m in messages if p == "preparing"] == [
        "Preparing drives for sync...",
        "Preparing drives (1/2): PrepA",
        "Preparing drives (2/2): PrepB",
    ]
    assert messages.index(("preparing", "Preparing drives (2/2): PrepB")) < messages.index(("syncing", "Syncing 2 drives..."))


def _batch_of(test_db, monkeypatch, tmp_path, names):
    """A batch job over one drive per name, each with its folder; the rclone step is the caller's."""
    monkeypatch.setattr(settings, "config_dir", tmp_path / "config")
    monkeypatch.setattr(settings, "gdrive_dir", tmp_path / "posters")
    drives = [_make_drive_and_job(test_db, drive_id=f"side-{name}", name=name)[0] for name in names]
    job = Job(job_type="sync_all", status="pending", progress=0, message="queued")
    test_db.add(job)
    test_db.commit()
    test_db.refresh(job)
    for name in names:
        (tmp_path / "posters" / "MM2K" / name).mkdir(parents=True)
    return PosterSyncService(test_db), job, drives


def _syncing_reports(service, job, drives, rclone_step):
    """The (progress, message) pairs a batch reports while its rclone step runs."""
    reports = []

    def _fake_batch(tasks, max_workers=1, progress_callback=None):
        rclone_step(progress_callback)
        return {t["result_key"]: {"success": True, "files_transferred": 0} for t in tasks}

    service.rclone.sync_multiple_folders = _fake_batch
    result = service.sync_multiple_drives([d.id for d in drives], job_id=job.id, max_workers=3,
        progress_callback=lambda phase, current, total, message: reports.append((phase, current, message)))
    assert result["success"] is True
    return [(current, message) for phase, current, message in reports if phase == "syncing"][1:]


def test_batch_progress_one_drive_after_another(test_db, monkeypatch, tmp_path):
    """Each drive's reports land in its own slice of the bar, under its own name."""
    service, job, drives = _batch_of(test_db, monkeypatch, tmp_path, ["SideA", "SideB"])

    def rclone_step(report):
        report(0, "SideA", "Checking files: 4000/4000", 4000, 0, "checking")
        report(0, "SideA", "", 0, 0, "done")
        report(1, "SideB", "Checking files: 10/10", 10, 0, "checking")
        report(1, "SideB", "", 0, 0, "done")

    assert _syncing_reports(service, job, drives, rclone_step) == [
        (19, "SideA (1/2): Checking files: 4000/4000"),
        (39, "SideB (2/2): Checking files: 10/10"),
    ]


def test_batch_progress_follows_the_first_drive_still_syncing(test_db, monkeypatch, tmp_path):
    """Side by side, the message stays with the first unfinished drive; the drives behind it only move the bar."""
    service, job, drives = _batch_of(test_db, monkeypatch, tmp_path, ["SideA", "SideB", "SideC"])

    def rclone_step(report):
        report(1, "SideB", "Checking files: 5/10", 5, 0, "checking")           # behind SideA, which has said nothing yet
        report(0, "SideA", "Checking files: 1/10", 1, 0, "checking")
        report(1, "SideB", "Checking files: 4000/4000", 4000, 0, "checking")   # moves the bar under SideA's message
        report(1, "SideB", "", 0, 0, "done")
        report(2, "SideC", "Checking files: 9/10", 9, 0, "checking")
        report(0, "SideA", "", 0, 0, "done")
        report(2, "SideC", "Checking files: 10/10", 10, 0, "checking")         # the first unfinished drive now
        report(2, "SideC", "", 0, 0, "done")

    reports = _syncing_reports(service, job, drives, rclone_step)

    assert [message for _, message in reports] == [
        "SideA (1/3): Checking files: 1/10",
        "SideA (1/3): Checking files: 1/10",
        "SideA (1/3): Checking files: 1/10",
        "SideC (3/3): Checking files: 10/10",
    ]
    progress = [current for current, _ in reports]
    assert progress == sorted(set(progress)), "the bar only moves forward"
    assert progress[-1] == 47  # two finished drives count in full: 5 + 2 x 20, plus SideC's own checking


def test_batch_progress_passes_over_a_drive_that_stepped_aside(test_db, monkeypatch, tmp_path):
    """A drive waiting to sync alone leaves the message to the next drive, and has it again for its own sync."""
    service, job, drives = _batch_of(test_db, monkeypatch, tmp_path, ["SideA", "SideB"])

    def rclone_step(report):
        report(0, "SideA", "Checking files: 10/10", 10, 0, "checking")
        report(0, "SideA", "", 0, 0, "waiting")
        report(1, "SideB", "Checking files: 3/3", 3, 0, "checking")
        report(1, "SideB", "", 0, 0, "done")
        report(0, "SideA", "Movie (2020).jpg", 10, 60, "transferring", 60)
        report(0, "SideA", "", 0, 0, "done")

    reports = _syncing_reports(service, job, drives, rclone_step)

    assert [message for _, message in reports] == [
        "SideA (1/2): Checking files: 10/10",
        "SideB (2/2): Checking files: 3/3",
        "SideA (1/2): Syncing files: 60/60 transferred | Movie (2020).jpg",
    ]
    progress = [current for current, _ in reports]
    assert progress == sorted(progress) and progress[-1] == 65


def test_batch_progress_never_moves_back(test_db, monkeypatch, tmp_path):
    """A late check line after downloads began changes the message, not the bar."""
    import services.sync_base as sync_base

    service, job, drives = _batch_of(test_db, monkeypatch, tmp_path, ["SideA", "SideB"])
    clock = iter(range(0, 1000, 5))
    monkeypatch.setattr(sync_base, "time", SimpleNamespace(monotonic=lambda: next(clock)))

    def rclone_step(report):
        report(0, "SideA", "Checking files: 10/10", 10, 0, "checking")
        report(0, "SideA", "Movie (2020).jpg", 10, 5, "transferring", 10)
        report(0, "SideA", "Checking files: 11/11", 11, 5, "checking")
        report(0, "SideA", "", 0, 0, "done")

    reports = _syncing_reports(service, job, drives, rclone_step)

    assert [message for _, message in reports][-1] == "SideA (1/2): Checking files: 11/11"
    progress = [current for current, _ in reports]
    assert progress == sorted(progress) and progress[-1] == 27  # 5 + half of SideA's 30, plus half of its downloads


def test_a_stop_reaches_a_drive_syncing_behind_the_first(test_db, monkeypatch, tmp_path):
    import services.sync_base as sync_base
    from core.job_cancel import JobCancelled

    service, job, drives = _batch_of(test_db, monkeypatch, tmp_path, ["SideA", "SideB"])
    stop = []
    monkeypatch.setattr(sync_base, "check_cancelled", lambda job_id: (_ for _ in ()).throw(JobCancelled()) if stop else None)

    def rclone_step(report):
        report(0, "SideA", "Checking files: 1/10", 1, 0, "checking")
        stop.append(True)
        report(1, "SideB", "Checking files: 1/10", 1, 0, "checking")

    with pytest.raises(JobCancelled):
        _syncing_reports(service, job, drives, rclone_step)


def test_sync_drive_reports_database_progress_once_per_percent_step(test_db, monkeypatch, tmp_path):
    """The database pass reports each percent step once, however many files the drive holds."""
    monkeypatch.setattr(settings, "config_dir", tmp_path / "config")
    local_dir = tmp_path / "posters" / "MM2K" / "TrackDrive"
    local_dir.mkdir(parents=True)
    monkeypatch.setattr(settings, "gdrive_dir", tmp_path / "posters")

    drive, job = _make_drive_and_job(test_db, drive_id="sync-progress-steps")
    for n in range(200):
        (local_dir / f"poster_{n:03d}.jpg").write_bytes(b"img")

    service = PosterSyncService(test_db)
    monkeypatch.setattr(
        service.rclone,
        "sync_folder",
        lambda drive_id, local_path, drive_name=None, progress_callback=None, exclude_dirs=None: {
            "success": True,
            "files_transferred": 200,
        },
    )

    reports = []
    result = service.sync_drive(drive_id=drive.id, job_id=job.id,
        progress_callback=lambda phase, current, total, message: reports.append((phase, current, message)))

    assert result["success"] is True
    assert result["added"] == 200
    per_file = [(current, message) for phase, current, message in reports if message.startswith("Updating database (")]
    assert [current for current, _ in per_file] == list(range(80, 95))
    assert per_file[0][1] == "Updating database (1/200)"
