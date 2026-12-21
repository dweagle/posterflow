"""
Database Maintenance API

Endpoints for database cleanup and maintenance operations.
"""

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session
from typing import Any, Dict, List
import os

from database import get_db
from models.poster import Poster
from models.drive import Drive
from models.artwork import Artwork
from models.artwork_drive import ArtworkDrive
from core.logging import LogTags, log_info, log_success, log_warning, log_user_action


def _orphan_reason(drive: Any, fallback_id: str | None) -> tuple[str, str]:
    """Classify why a record whose file is gone is orphaned, based on its drive's state.
    Shared by posters and artwork so both report identical reasons."""
    if drive is None:
        return (fallback_id or "Unknown", "Drive record missing")
    if not drive.subscribed:
        return (drive.name, "Drive unsubscribed")
    if getattr(drive, "is_deprecated", False):
        return (drive.name, "Drive deprecated")
    return (drive.name, "File deleted from disk")

router = APIRouter(prefix="/api/database", tags=["database"])


class OrphanedRecord(BaseModel):
    id: int
    asset_type: str  # "poster" or "artwork"
    file_name: str
    file_path: str
    drive_id: str
    drive_name: str
    reason: str
    downloaded_at: str | None
    last_processed: str | None


class CleanupPreview(BaseModel):
    total_records: int
    orphaned_count: int
    by_location: Dict[str, int]  # how many per drive name, the same as by_drive
    by_drive: Dict[str, int]
    would_delete: int
    orphaned_records: List[OrphanedRecord] | None  # every record, when the full list is asked for
    sample_records: List[OrphanedRecord] | None    # the first ten, when it is not


class CleanupDone(BaseModel):
    success: bool
    deleted_count: int
    poster_records_deleted: int
    artwork_records_deleted: int
    deleted_ids: List[int]  # the first 100
    by_location: Dict[str, int]
    drive_counters_refreshed: int
    message: str


@router.get("/cleanup/preview")
def preview_cleanup(full: bool = False, db: Session = Depends(get_db)) -> CleanupPreview:
    """
    Preview orphaned poster records that would be deleted.
    Shows records where the file_path doesn't exist on disk.
    
    Args:
        full: If True, returns all orphaned records. If False, returns only first 10 as samples.
    
    Returns summary statistics and sample/full records.
    """
    try:
        log_info(LogTags.DATABASE, "Starting cleanup preview...")
        
        # Build drive id -> Drive object map for state checks
        drives = db.query(Drive).all()
        drive_id_to_drive: Dict[str, Drive] = {d.drive_id: d for d in drives}

        # Exclude internal tracking records (e.g. border replacer cache entries).
        # These are not real poster inventory and are managed separately.
        all_records = db.query(Poster).filter(Poster.drive_id != "border_processed").all()

        # Artwork rows are scanned against their own ArtworkDrive state, same rules.
        artwork_drives = db.query(ArtworkDrive).all()
        artwork_drive_map: Dict[str, ArtworkDrive] = {d.drive_id: d for d in artwork_drives}
        artwork_records = db.query(Artwork).all()

        orphaned = []
        by_drive_name: Dict[str, int] = {}

        # Check each record
        for poster in all_records:
            if not os.path.exists(poster.file_path):
                drive = drive_id_to_drive.get(poster.drive_id)
                drive_name, reason = _orphan_reason(drive, poster.drive_id)
                orphaned.append({
                    'id': poster.id,
                    'asset_type': 'poster',
                    'file_name': os.path.basename(poster.file_path),
                    'file_path': poster.file_path,
                    'drive_id': poster.drive_id,
                    'drive_name': drive_name,
                    'reason': reason,
                    'downloaded_at': poster.downloaded_at.isoformat() if poster.downloaded_at else None,
                    'last_processed': poster.last_processed.isoformat() if poster.last_processed else None
                })
                by_drive_name[drive_name] = by_drive_name.get(drive_name, 0) + 1

        for art in artwork_records:
            if not os.path.exists(art.file_path):
                drive = artwork_drive_map.get(art.artwork_drive_id)
                drive_name, reason = _orphan_reason(drive, art.artwork_drive_id)
                orphaned.append({
                    'id': art.id,
                    'asset_type': 'artwork',
                    'file_name': os.path.basename(art.file_path),
                    'file_path': art.file_path,
                    'drive_id': art.artwork_drive_id,
                    'drive_name': drive_name,
                    'reason': reason,
                    'downloaded_at': art.downloaded_at.isoformat() if art.downloaded_at else None,
                    'last_processed': art.last_processed.isoformat() if art.last_processed else None
                })
                by_drive_name[drive_name] = by_drive_name.get(drive_name, 0) + 1

        total_records = len(all_records) + len(artwork_records)
        log_info(
            LogTags.DATABASE,
            f"Found {len(orphaned)} orphaned records",
            total=total_records,
            orphaned=len(orphaned)
        )
        
        # Include all records if full=True, otherwise just first 10
        return CleanupPreview(
            total_records=total_records,
            orphaned_count=len(orphaned),
            by_location=by_drive_name,
            by_drive=by_drive_name,
            would_delete=len(orphaned),
            orphaned_records=orphaned if full else None,
            sample_records=None if full else orphaned[:10],
        )
        
    except Exception as e:
        log_warning(LogTags.DATABASE, f"Error previewing cleanup: {e}")
        raise HTTPException(status_code=500, detail="Error previewing cleanup")


@router.post("/cleanup/execute")
def execute_cleanup(
    confirm: bool = False,
    db: Session = Depends(get_db)
) -> CleanupDone:
    """
    Execute cleanup of orphaned poster records.
    Deletes records where the file_path doesn't exist on disk.
    
    Args:
        confirm: Must be True to actually execute (safety check)
        
    Returns summary of deleted records.
    """
    if not confirm:
        raise HTTPException(
            status_code=400,
            detail="Must pass confirm=true to execute cleanup"
        )
    
    try:
        log_user_action("Database cleanup requested", confirm=confirm)
        log_info(LogTags.DATABASE, "Starting database cleanup...")
        
        # Exclude internal tracking records — they are not user poster inventory
        all_records = db.query(Poster).filter(Poster.drive_id != "border_processed").all()

        deleted_ids = []
        deleted_paths = []
        by_location = {}
        poster_deleted = 0
        artwork_deleted = 0
        affected_poster_drives: set[str] = set()
        affected_artwork_drives: set[str] = set()

        # Check each poster record and delete if orphaned
        for poster in all_records:
            if not os.path.exists(poster.file_path):
                deleted_ids.append(poster.id)
                deleted_paths.append(poster.file_path)
                poster_deleted += 1
                affected_poster_drives.add(poster.drive_id)

                # Categorize
                if poster.file_path.startswith('/posters/gdrive/'):
                    location = '/posters/gdrive/'
                elif poster.file_path.startswith('/posters/assets/tmp/'):
                    location = '/posters/assets/tmp/'
                elif poster.file_path.startswith('/posters/assets/'):
                    location = '/posters/assets/'
                else:
                    location = 'other'

                by_location[location] = by_location.get(location, 0) + 1

                # Delete the record
                db.delete(poster)

        # Same for orphaned artwork records (source file gone from the artwork drive mirror).
        for art in db.query(Artwork).all():
            if not os.path.exists(art.file_path):
                deleted_ids.append(art.id)
                deleted_paths.append(art.file_path)
                artwork_deleted += 1
                affected_artwork_drives.add(art.artwork_drive_id)
                by_location['artwork'] = by_location.get('artwork', 0) + 1
                db.delete(art)

        # Drive cards keep their own counters (on-disk count, last synced): recount the drives
        # that lost rows so a hand-deleted folder reads "Not synced yet" instead of its old numbers.
        db.flush()
        drives_refreshed = 0
        if affected_poster_drives:
            from api.drives import refresh_drive_counters
            poster_drives = db.query(Drive).filter(Drive.drive_id.in_(list(affected_poster_drives))).all()
            drives_refreshed += refresh_drive_counters(db, poster_drives)["drives_checked"]
        if affected_artwork_drives:
            from api.artwork_drives import refresh_artwork_drive_counters
            artwork_drives = db.query(ArtworkDrive).filter(ArtworkDrive.drive_id.in_(list(affected_artwork_drives))).all()
            drives_refreshed += refresh_artwork_drive_counters(db, artwork_drives)["drives_checked"]

        # Commit all deletions
        db.commit()

        total_deleted = poster_deleted + artwork_deleted
        log_success(
            LogTags.DATABASE,
            f"Cleanup complete: deleted {total_deleted} orphaned records ({poster_deleted} poster, {artwork_deleted} artwork); refreshed counters on {drives_refreshed} drive(s)",
            deleted=total_deleted,
            drives_refreshed=drives_refreshed,
            by_location=by_location
        )
        log_user_action("Database cleanup completed", deleted_count=total_deleted)

        return CleanupDone(
            success=True,
            deleted_count=total_deleted,
            poster_records_deleted=poster_deleted,
            artwork_records_deleted=artwork_deleted,
            deleted_ids=deleted_ids[:100],
            by_location=by_location,
            drive_counters_refreshed=drives_refreshed,
            message=f'Successfully deleted {total_deleted} orphaned records ({poster_deleted} poster, {artwork_deleted} artwork)',
        )
        
    except Exception as e:
        db.rollback()
        log_warning(LogTags.DATABASE, f"Error executing cleanup: {e}")
        raise HTTPException(status_code=500, detail="Error executing cleanup")
