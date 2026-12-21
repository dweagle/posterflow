from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func
from sqlalchemy.orm import Session
from typing import List, Dict, Any, Optional
from typing import Literal
from uuid import uuid4
import os
import traceback
import shutil
import json
import threading
from pydantic import BaseModel, ConfigDict
from datetime import datetime
from pathlib import Path

from database import get_db
from models.drive import Drive
from models.artwork_drive import ArtworkDrive
from models.job import Job, JOB_STATUS_PENDING, JOB_TYPE_SYNC_ONE
from models.poster import Poster
from models.schedule import Schedule
from models.setting import get_setting, upsert_setting
from core.logging import LogTags, log_info, log_debug, log_warning, log_error, log_user_action
from core.job_queue import job_queue
from services.drive_loader import get_drive_descriptions
from services.sync_base import clear_drive_sync_counters, drive_has_sync_counters
from services.new_drives import (
    clear_new_drives, forget_new_drives, load_new_drives, mark_new_drives_seen, record_new_drives,
)
from util.api_models import AnswerModel
from util.drive_priority import restore_drive_position, stash_drive_position
from util.image_types import IMAGE_EXTENSIONS
from util.poster_styles import CUSTOM_STYLE, DRIVE_STYLES

router = APIRouter(prefix="/api/drives", tags=["drives"])

SETTING_POSTER_DRIVE_PRIORITY = "poster_drive_priority"
SETTING_POSTER_DRIVE_PRIORITY_REMOVED = "poster_drive_priority_removed"

# Serializes read-modify-write of the priority blob; must be held across the commit
_PRIORITY_LOCK = threading.Lock()


def _load_removed_priority_map(db: Session) -> Dict[str, int]:
    """Load temporarily removed drive positions keyed by drive id."""
    removed_setting = get_setting(db, SETTING_POSTER_DRIVE_PRIORITY_REMOVED)
    if not removed_setting or not removed_setting.value:
        return {}

    try:
        removed_data = json.loads(removed_setting.value)
    except json.JSONDecodeError:
        log_warning(LogTags.DRIVES, "Skipping removed-priority restore due to invalid JSON")
        return {}

    if not isinstance(removed_data, dict):
        return {}

    normalized: Dict[str, int] = {}
    for key, value in removed_data.items():
        try:
            normalized[str(key)] = max(0, int(value))
        except (TypeError, ValueError):
            continue
    return normalized


def _save_removed_priority_map(db: Session, removed_map: Dict[str, int]) -> None:
    """Persist temporarily removed drive positions for future resubscribe restores."""
    upsert_setting(db, SETTING_POSTER_DRIVE_PRIORITY_REMOVED, json.dumps(removed_map))


def _prune_drive_from_priority(db: Session, drive_id: int) -> bool:
    """Remove a drive id from poster drive priority setting if present."""
    priority_setting = get_setting(db, SETTING_POSTER_DRIVE_PRIORITY)
    if not priority_setting or not priority_setting.value:
        return False

    try:
        priority_data = json.loads(priority_setting.value)
    except json.JSONDecodeError:
        log_warning(LogTags.DRIVES, "Skipping priority prune due to invalid poster_drive_priority JSON")
        return False

    drive_ids = priority_data.get("drive_ids", [])
    if not isinstance(drive_ids, list):
        return False

    new_ids, new_map, removed = stash_drive_position(drive_ids, _load_removed_priority_map(db), drive_id)
    if not removed:
        return False

    priority_data["drive_ids"] = new_ids
    if "enabled_styles" not in priority_data or not isinstance(priority_data.get("enabled_styles"), list):
        priority_data["enabled_styles"] = list(DRIVE_STYLES)

    upsert_setting(db, SETTING_POSTER_DRIVE_PRIORITY, json.dumps(priority_data))
    _save_removed_priority_map(db, new_map)
    return True


def _restore_drive_to_priority(db: Session, drive_id: int) -> bool:
    """Reinsert a previously-pruned drive into poster priority if a saved position exists."""
    removed_map = _load_removed_priority_map(db)
    if str(drive_id) not in removed_map:
        return False

    priority_setting = get_setting(db, SETTING_POSTER_DRIVE_PRIORITY)
    priority_data: Dict[str, Any] = {}
    if priority_setting and priority_setting.value:
        try:
            priority_data = json.loads(priority_setting.value)
        except json.JSONDecodeError:
            log_warning(LogTags.DRIVES, "Skipping priority restore due to invalid poster_drive_priority JSON")
            return False

    drive_ids = priority_data.get("drive_ids", [])
    if not isinstance(drive_ids, list):
        drive_ids = []

    new_ids, new_map, restored = restore_drive_position(drive_ids, removed_map, drive_id)
    if restored:
        priority_data["drive_ids"] = new_ids
        if "enabled_styles" not in priority_data or not isinstance(priority_data.get("enabled_styles"), list):
            priority_data["enabled_styles"] = list(DRIVE_STYLES)
        upsert_setting(db, SETTING_POSTER_DRIVE_PRIORITY, json.dumps(priority_data))
    if new_map != removed_map:
        _save_removed_priority_map(db, new_map)
    return restored


def _append_drive_to_priority(db: Session, drive_id: int) -> bool:
    """Append a drive to the bottom of poster priority if it isn't already in the list."""
    priority_setting = get_setting(db, SETTING_POSTER_DRIVE_PRIORITY)
    priority_data: Dict[str, Any] = {}
    if priority_setting and priority_setting.value:
        try:
            priority_data = json.loads(priority_setting.value)
        except json.JSONDecodeError:
            priority_data = {}
    drive_ids = priority_data.get("drive_ids", [])
    if not isinstance(drive_ids, list):
        drive_ids = []
    if any(str(existing_id) == str(drive_id) for existing_id in drive_ids):
        return False
    drive_ids.append(drive_id)
    priority_data["drive_ids"] = drive_ids
    if "enabled_styles" not in priority_data or not isinstance(priority_data.get("enabled_styles"), list):
        priority_data["enabled_styles"] = list(DRIVE_STYLES)
    upsert_setting(db, SETTING_POSTER_DRIVE_PRIORITY, json.dumps(priority_data))
    return True


DriveStyle = Literal[*DRIVE_STYLES]

class DriveSchema(AnswerModel):
    id: int
    name: str
    display_name: str | None = None
    drive_id: str
    style_type: str
    description: str | None = None
    subscribed: bool
    sync_enabled: bool
    priority: int
    custom_path: str | None
    is_custom: bool
    is_deprecated: bool
    last_synced: datetime | None
    last_rename_processed: datetime | None = None
    sync_file_count: int = 0
    last_files_transferred: int = 0
    poster_count: int = 0
    unprocessed_count: int = 0

    model_config = ConfigDict(from_attributes=True)

class DriveUpdateRequest(BaseModel):
    priority: int | None = None
    custom_path: str | None = None
    style_type: DriveStyle | None = None
    subscribed: bool | None = None
    sync_enabled: bool | None = None
    drive_id: str | None = None

class CustomDriveRequest(BaseModel):
    name: str
    drive_id: str | None = None
    style_type: DriveStyle = CUSTOM_STYLE
    custom_path: str | None = None
    priority: int = 0
    subscribed: bool = True
    sync_enabled: bool = True


class NewDriveEntry(BaseModel):
    id: int
    drive_id: str
    name: str
    display_name: str | None
    style_type: str | None
    added_at: str
    seen: bool


class NewDrives(BaseModel):
    poster: list[NewDriveEntry]
    artwork: list[NewDriveEntry]
    unseen_count: int


class NewDrivesUpdated(BaseModel):
    success: bool


class DriveSubscribed(BaseModel):
    message: str
    drive: DriveSchema
    restored_to_priority: bool
    added_to_priority: bool
    scan_job_id: int | None


class DriveUnsubscribed(BaseModel):
    message: str
    drive: DriveSchema
    removed_from_priority: bool
    files_deleted: bool
    poster_records_deleted: int


class DriveDeleted(BaseModel):
    message: str
    poster_records_deleted: int
    schedules_deleted: int
    files_deleted: bool


class DrivesReloaded(BaseModel):
    success: Literal[True]
    added: int
    updated: int
    deprecated: int
    reactivated: int
    file_counts_updated: int


class DrivesReloadFailed(BaseModel):
    success: Literal[False]
    error: str


class DriveFilesCounted(BaseModel):
    success: bool
    drives_checked: int
    total_files: int


@router.get("/", response_model=List[DriveSchema])
def list_drives(db: Session = Depends(get_db)) -> List[DriveSchema]:
    """
    List all available drives from database.
    If database is empty, load from drives.json.
    Ordered by priority (highest first), then name.
    """
    # Check if drives exist in database
    drives = db.query(Drive).order_by(Drive.priority.desc(), Drive.name).all()
    
    # If no drives, load from drives.json
    if not drives:
        log_info(LogTags.STARTUP, "No drives in database, loading from drives.json")
        load_drives_from_json(db)
        drives = db.query(Drive).order_by(Drive.priority.desc(), Drive.name).all()
    
    # Descriptions are static reference data read from the drives.json source
    descriptions = get_drive_descriptions()

    # Poster counts per drive in two aggregate queries (backed by
    # ix_posters_drive_last_processed) instead of two COUNTs per drive.
    total_counts = poster_row_counts(db)
    unprocessed_counts = dict(
        db.query(Poster.drive_id, func.count(Poster.id))
        .filter(Poster.last_processed.is_(None))
        .group_by(Poster.drive_id)
        .all()
    )

    # Self-heal: a folder removed by hand, then its rows dropped by Database cleanup, leaves the
    # old counters behind. One stat per such drive puts it back to "Not synced yet".
    healed = []
    for drive in drives:
        if drive_has_sync_counters(drive) and not total_counts.get(drive.drive_id) and not drive.get_local_path(validate=False).exists():
            clear_drive_sync_counters(drive)
            healed.append(drive.name)

    drive_schemas = []
    for drive in drives:
        drive_dict = {
            'id': drive.id,
            'name': drive.name,
            'display_name': drive.display_name,
            'drive_id': drive.drive_id,
            'style_type': drive.style_type,
            'description': descriptions.get(drive.drive_id),
            'subscribed': drive.subscribed,
            'sync_enabled': drive.sync_enabled,
            'priority': drive.priority,
            'custom_path': drive.custom_path,
            'is_custom': drive.is_custom,
            'is_deprecated': drive.is_deprecated,
            'last_synced': drive.last_synced,
            'last_rename_processed': drive.last_rename_processed,
            'sync_file_count': drive.sync_file_count,
            'last_files_transferred': drive.last_files_transferred,
            'poster_count': total_counts.get(drive.drive_id, 0),
            'unprocessed_count': unprocessed_counts.get(drive.drive_id, 0)
        }
        drive_schemas.append(DriveSchema(**drive_dict))
    
    if healed:
        db.commit()
        log_info(LogTags.DRIVES, f"Cleared stale sync counters for {len(healed)} drive(s) with no folder and no index rows: {', '.join(healed)}")

    return drive_schemas

def _new_drive_items(db: Session, domain: str, model) -> List[NewDriveEntry]:
    """Flagged drives that are still on the community list, oldest flag first."""
    entries = load_new_drives(db, domain)
    if not entries:
        return []
    rows = db.query(model).filter(model.drive_id.in_(list(entries)), model.is_deprecated == False).all()
    items = [
        NewDriveEntry(
            id=row.id,
            drive_id=row.drive_id,
            name=row.name,
            display_name=row.display_name,
            style_type=getattr(row, "style_type", None),
            added_at=entries[row.drive_id]["added_at"],
            seen=entries[row.drive_id]["seen"],
        )
        for row in rows
    ]
    items.sort(key=lambda item: (item.added_at, item.name))
    return items


@router.get("/new")
def list_new_drives(db: Session = Depends(get_db)) -> NewDrives:
    """Preset poster + artwork drives that recently joined the community lists.
    Feeds the sidebar badge (unseen_count) and the New tags on the GDrives page."""
    poster = _new_drive_items(db, "poster", Drive)
    artwork = _new_drive_items(db, "artwork", ArtworkDrive)
    unseen_count = sum(1 for item in poster + artwork if not item.seen)
    return NewDrives(poster=poster, artwork=artwork, unseen_count=unseen_count)


@router.post("/new/seen")
def mark_new_drives_seen_route(db: Session = Depends(get_db)) -> NewDrivesUpdated:
    """The user opened the GDrives page: clear the sidebar badge, keep the New tags."""
    for domain in ("poster", "artwork"):
        mark_new_drives_seen(db, domain)
    db.commit()
    return NewDrivesUpdated(success=True)


@router.post("/new/dismiss")
def dismiss_new_drives(db: Session = Depends(get_db)) -> NewDrivesUpdated:
    """Drop every new-drive flag (badge and tags) at the user's request."""
    for domain in ("poster", "artwork"):
        clear_new_drives(db, domain)
    db.commit()
    log_user_action("Dismissed new community drive notices")
    return NewDrivesUpdated(success=True)


@router.post("/{drive_id}/subscribe")
def subscribe_drive(drive_id: int, add_to_priority: bool = False, db: Session = Depends(get_db)) -> DriveSubscribed:
    """Subscribe to a drive for syncing"""
    drive = db.query(Drive).filter(Drive.id == drive_id).first()
    if not drive:
        raise HTTPException(status_code=404, detail="Drive not found")

    drive.subscribed = True
    forget_new_drives(db, "poster", [drive.drive_id])
    with _PRIORITY_LOCK:
        restored_to_priority = _restore_drive_to_priority(db, drive.id)
        added_to_priority = False
        if add_to_priority and not restored_to_priority:
            added_to_priority = _append_drive_to_priority(db, drive.id)
        db.commit()
    db.refresh(drive)

    log_message = f"Subscribed to drive: {drive.name} ({drive.style_type})"
    if restored_to_priority:
        log_message += " (restored to poster priority)"
    elif added_to_priority:
        log_message += " (added to poster priority)"
    log_user_action(log_message)

    # Auto-scan local folder for drives with GDrive sync disabled.
    # This ensures any files already on disk are indexed immediately after subscribe.
    scan_job_id: int | None = None
    if not drive.sync_enabled:
        from modules.sync import run_sync_one_job
        captured_drive_id = drive.id
        scan_job = Job(
            job_type=JOB_TYPE_SYNC_ONE,
            target=drive.name,
            status=JOB_STATUS_PENDING,
            progress=0,
            message=f"Queued initial scan for {drive.name}",
        )
        db.add(scan_job)
        db.commit()
        db.refresh(scan_job)
        scan_job_id = scan_job.id
        log_info(LogTags.DRIVES, f"Auto-scan queued for local-only drive '{drive.name}'", drive=drive.name, job_id=scan_job_id)
        job_queue.submit(run_sync_one_job, scan_job_id, captured_drive_id, scan_job_id, triggered_by="auto-scan", db=db)

    return DriveSubscribed(
        message=f"Subscribed to {drive.name}",
        drive=DriveSchema.model_validate(drive),
        restored_to_priority=restored_to_priority,
        added_to_priority=added_to_priority,
        scan_job_id=scan_job_id,
    )

@router.post("/{drive_id}/unsubscribe")
def unsubscribe_drive(drive_id: int, delete_files: bool = False, db: Session = Depends(get_db)) -> DriveUnsubscribed:
    """Unsubscribe from a drive. With delete_files, also remove the downloaded local
    folder and its poster index rows (resubscribing re-syncs from scratch)."""
    drive = db.query(Drive).filter(Drive.id == drive_id).first()
    if not drive:
        raise HTTPException(status_code=404, detail="Drive not found")

    drive.subscribed = False

    poster_records_deleted = 0
    folder_path = None
    if delete_files:
        folder_path = drive.get_local_path(validate=False)
        poster_records_deleted = db.query(Poster).filter(Poster.drive_id == drive.drive_id).delete()
        drive.sync_file_count = 0
        drive.last_files_transferred = 0
        drive.last_synced = None

    with _PRIORITY_LOCK:
        removed_from_priority = _prune_drive_from_priority(db, drive.id)
        db.commit()
    db.refresh(drive)

    # Outside the lock so a big folder delete can't stall other requests
    files_deleted = False
    if folder_path is not None and folder_path.exists():
        try:
            shutil.rmtree(folder_path)
            files_deleted = True
            log_info(LogTags.DRIVES, f"Deleted folder: {folder_path}")
        except Exception as e:
            log_error(LogTags.DRIVES, f"Failed to delete folder {folder_path}: {e}\n{traceback.format_exc()}")

    log_message = f"Unsubscribed from drive: {drive.name}"
    if removed_from_priority:
        log_message += " (removed from poster priority)"
    if delete_files:
        log_message += f" ({poster_records_deleted} poster records deleted"
        log_message += ", local files deleted)" if files_deleted else ")"
    log_user_action(log_message)
    return DriveUnsubscribed(
        message=f"Unsubscribed from {drive.name}",
        drive=DriveSchema.model_validate(drive),
        removed_from_priority=removed_from_priority,
        files_deleted=files_deleted,
        poster_records_deleted=poster_records_deleted,
    )

@router.patch("/{drive_id}", response_model=DriveSchema)
def update_drive(drive_id: int, request: DriveUpdateRequest, db: Session = Depends(get_db)) -> DriveSchema:
    """Update drive settings (priority, custom path, style, sync inclusion)"""
    drive = db.query(Drive).filter(Drive.id == drive_id).first()
    if not drive:
        raise HTTPException(status_code=404, detail="Drive not found")
    
    changes = []
    if request.priority is not None:
        drive.priority = request.priority
        changes.append(f"priority={request.priority}")
    
    if 'custom_path' in request.model_fields_set:
        drive.custom_path = request.custom_path or None
        changes.append(f"custom_path={request.custom_path}")

    if request.style_type is not None:
        if not drive.is_custom:
            raise HTTPException(status_code=400, detail="Style type can only be changed for custom drives")
        drive.style_type = request.style_type
        changes.append(f"style_type={request.style_type}")

    if request.subscribed is not None:
        if not drive.is_custom:
            raise HTTPException(status_code=400, detail="Sync inclusion can only be changed here for custom drives")
        drive.subscribed = request.subscribed
        changes.append(f"subscribed={request.subscribed}")

    if request.sync_enabled is not None:
        drive.sync_enabled = request.sync_enabled
        changes.append(f"sync_enabled={request.sync_enabled}")

    if request.drive_id is not None:
        if not drive.is_custom:
            raise HTTPException(status_code=400, detail="Google Drive ID can only be changed for custom drives")

        requested_drive_id = request.drive_id.strip()
        if not requested_drive_id:
            requested_drive_id = f"manual-{uuid4()}"

        if requested_drive_id != drive.drive_id:
            existing = db.query(Drive).filter(Drive.drive_id == requested_drive_id).first()
            if existing:
                raise HTTPException(status_code=400, detail="Drive ID already exists")

            db.query(Poster).filter(Poster.drive_id == drive.drive_id).update({"drive_id": requested_drive_id})
            drive.drive_id = requested_drive_id
            changes.append(f"drive_id={requested_drive_id}")
    
    db.commit()
    db.refresh(drive)
    
    if changes:
        log_user_action(f"Updated drive '{drive.name}': {', '.join(changes)}")
    
    return DriveSchema.model_validate(drive)

@router.post("/custom", response_model=DriveSchema)
def create_custom_drive(request: CustomDriveRequest, db: Session = Depends(get_db)) -> DriveSchema:
    """Create a custom user drive"""
    if request.style_type != CUSTOM_STYLE:
        raise HTTPException(status_code=400, detail="Custom drives must use Custom style")

    drive_id = (request.drive_id or "").strip()

    # Custom drives can omit Google Drive ID; generate internal unique identifier
    if not drive_id:
        drive_id = f"manual-{uuid4()}"

    # Check if drive_id already exists
    existing = db.query(Drive).filter(Drive.drive_id == drive_id).first()
    if existing:
        raise HTTPException(status_code=400, detail="Drive ID already exists")
    
    drive = Drive(
        name=request.name,
        drive_id=drive_id,
        style_type=CUSTOM_STYLE,
        custom_path=request.custom_path,
        priority=request.priority,
        is_custom=True,
        subscribed=request.subscribed,
        sync_enabled=request.sync_enabled,
    )
    
    db.add(drive)
    db.commit()
    db.refresh(drive)
    
    log_user_action(f"Created custom drive: {drive.name} (Custom) - Drive ID: {drive.drive_id}")
    return DriveSchema.model_validate(drive)

@router.delete("/{drive_id}")
def delete_drive(
    drive_id: int,
    delete_files: bool = False,
    confirm: bool = False,
    db: Session = Depends(get_db),
) -> DriveDeleted:
    """
    Delete a drive from the database.
    Can delete custom drives or deprecated preset drives.
    Optionally delete associated poster files.
    
    Args:
        drive_id: ID of the drive to delete
        delete_files: If True, also delete poster files from disk
        confirm: Must be True to execute deletion
    """
    if not confirm:
        raise HTTPException(status_code=400, detail="Must pass confirm=true to delete drive")

    drive = db.query(Drive).filter(Drive.id == drive_id).first()
    if not drive:
        raise HTTPException(status_code=404, detail="Drive not found")
    
    # Only allow deleting custom drives or deprecated preset drives
    if not drive.is_custom and not drive.is_deprecated:
        raise HTTPException(status_code=400, detail="Cannot delete active preset drives. Only custom or deprecated drives can be deleted.")
    
    drive_name = drive.name
    drive_type = "custom" if drive.is_custom else "deprecated preset"
    
    # Determine the folder path for this drive using canonical model logic
    folder_path = drive.get_local_path(validate=False)
    
    # Delete poster records from database
    poster_count = db.query(Poster).filter(Poster.drive_id == drive.drive_id).count()
    db.query(Poster).filter(Poster.drive_id == drive.drive_id).delete()

    # Delete schedules that target this specific drive (they would fire against a missing drive)
    schedule_count = db.query(Schedule).filter(Schedule.drive_id == drive.id).count()
    if schedule_count:
        db.query(Schedule).filter(Schedule.drive_id == drive.id).delete()
        log_info(LogTags.DRIVES, f"Deleted {schedule_count} schedule(s) targeting removed drive: {drive_name}")
    
    # Delete files if requested
    files_deleted = False
    if delete_files and folder_path.exists():
        try:
            shutil.rmtree(folder_path)
            files_deleted = True
            log_info(LogTags.DRIVES, f"Deleted folder: {folder_path}")
        except Exception as e:
            log_error(LogTags.DRIVES, f"Failed to delete folder {folder_path}: {e}\n{traceback.format_exc()}")
            # Continue with database deletion even if file deletion fails
    
    # Delete drive record
    db.delete(drive)
    with _PRIORITY_LOCK:
        removed_from_priority = _prune_drive_from_priority(db, drive.id)
        db.commit()
    
    log_msg = f"Deleted {drive_type} drive: {drive_name} ({poster_count} poster records)"
    if files_deleted:
        log_msg += " and poster files"
    if removed_from_priority:
        log_msg += " (removed from poster priority)"
    if schedule_count:
        log_msg += f" ({schedule_count} schedule(s) removed)"
    log_user_action(log_msg)
    
    return DriveDeleted(
        message=f"Deleted {drive_name}",
        poster_records_deleted=poster_count,
        schedules_deleted=schedule_count,
        files_deleted=files_deleted,
    )

@router.post("/reload")
def reload_drives(db: Session = Depends(get_db)) -> DrivesReloaded | DrivesReloadFailed:
    """
    Manually reload drives from hybrid source (remote with local fallback).
    Adds new drives but doesn't remove existing ones.
    Also refreshes filesystem file counts for all subscribed drives.
    """
    log_user_action("Reloading drives from remote source...")
    from services.drive_loader import load_drives_data
    
    try:
        drives_data = load_drives_data()
        result = load_drives_from_json(db, drives_data)
        if not result["success"]:
            return DrivesReloadFailed(success=False, error=result["error"])
        log_user_action(f"Drives reloaded: {result['added']} added, {result['updated']} updated, {result['deprecated']} deprecated, {result['reactivated']} reactivated")

        # Also refresh file counts from filesystem
        count_result = update_file_counts(db)

        return DrivesReloaded(**result, file_counts_updated=count_result["drives_checked"])
    except Exception as e:
        log_error(LogTags.DRIVES, f"Failed to reload drives: {e}\n{traceback.format_exc()}")
        return DrivesReloadFailed(success=False, error=str(e))

@router.post("/refresh-counts")
def refresh_file_counts(db: Session = Depends(get_db)) -> DriveFilesCounted:
    """
    Refresh filesystem file counts for all drives.
    Counts actual files in each drive's directory and updates sync_file_count.
    """
    log_user_action("Refreshing file counts from filesystem...")
    return DriveFilesCounted(**update_file_counts(db))

def _count_drive_files(drive_path: Path) -> int:
    # Same extension set as the sync scan; os.walk needs no per-file stat (NFS)
    return sum(
        1 for _root, _dirs, names in os.walk(drive_path)
        for name in names
        if os.path.splitext(name)[1].lower() in IMAGE_EXTENSIONS
    )


def poster_row_counts(db: Session) -> Dict[str, int]:
    """Index rows per drive_id (backed by ix_posters_drive_last_processed)."""
    return dict(db.query(Poster.drive_id, func.count(Poster.id)).group_by(Poster.drive_id).all())


def refresh_drive_counters(db: Session, drives: List[Drive]) -> Dict[str, int]:
    """Recount each drive's files on disk into sync_file_count. A drive with no folder and no
    index rows has nothing synced any more, so all its counters clear and the card reads
    "Not synced yet" (the same end state as unsubscribe + delete files). The caller commits."""
    row_counts = poster_row_counts(db)
    drives_checked = 0
    total_files = 0
    for drive in drives:
        try:
            drive_path = drive.get_local_path(validate=False)
            if drive_path.exists():
                file_count = _count_drive_files(drive_path)
                drive.sync_file_count = file_count
                total_files += file_count
                log_debug(LogTags.DRIVES, f"{drive.name}: {file_count} files", drive=drive.name, file_count=file_count)
            elif row_counts.get(drive.drive_id):
                drive.sync_file_count = 0
                log_debug(LogTags.DRIVES, f"{drive.name}: directory not found, set to 0", drive=drive.name)
            else:
                clear_drive_sync_counters(drive)
                log_debug(LogTags.DRIVES, f"{drive.name}: directory not found and no index rows, cleared sync counters", drive=drive.name)
            drives_checked += 1
        except Exception as e:
            log_error(LogTags.DRIVES, f"Error counting files for {drive.name}: {e}\n{traceback.format_exc()}", drive=drive.name, error=str(e))
    return {"drives_checked": drives_checked, "total_files": total_files}


def update_file_counts(db: Session) -> Dict[str, Any]:
    """
    Update sync_file_count for all drives by counting actual files in their directories.
    Returns dict with counts updated.
    """
    counts = refresh_drive_counters(db, db.query(Drive).all())
    db.commit()
    log_info(LogTags.DRIVES, f"File counts refreshed: {counts['drives_checked']} drives checked, {counts['total_files']} total files", **counts)
    return {"success": True, **counts}


def load_drives_from_json(db: Session, drives_data: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """
    Load drives from provided data or from legacy path into database.
    Syncs preset drives: adds new ones, updates existing ones, marks deprecated ones.
    Custom drives (is_custom=True) are never marked as deprecated.
    
    Args:
        db: Database session
        drives_data: Optional dictionary containing drives data from remote URL or cache.
                     Must be provided (no local fallback).
    
    Returns:
        Dictionary with success status and counts of added/updated/deprecated drives
    """
    if drives_data is None:
        return {"success": False, "error": "No drives data provided. Remote fetch or cache required."}
    
    # Track all preset drive_ids from the JSON file
    preset_drive_ids = set()
    
    # Load/update drives from data
    added_count = 0
    updated_count = 0
    reactivated_count = 0
    
    total_drives_in_source = len(drives_data.get("drives", []))
    log_info(LogTags.DRIVES, f"Processing {total_drives_in_source} drives from source")

    # Only flag "new" drives once the list has been seeded; a fresh install's first load is not news.
    had_presets = db.query(Drive.id).filter(Drive.is_custom == False).first() is not None
    newly_listed: List[tuple[str, str]] = []

    for drive_data in drives_data.get("drives", []):
        drive_id = drive_data["drive_id"]
        preset_drive_ids.add(drive_id)
        
        # Check if drive already exists
        existing = db.query(Drive).filter(Drive.drive_id == drive_id).first()
        if not existing:
            # Add new preset drive
            drive = Drive(
                name=drive_data["name"],
                display_name=drive_data.get("display_name"),
                drive_id=drive_id,
                style_type=drive_data["style_type"],
                subscribed=False,
                is_custom=False,
                is_deprecated=False
            )
            db.add(drive)
            added_count += 1
            newly_listed.append((drive_id, drive_data.get("display_name") or drive_data["name"]))
        else:
            # Update existing drive
            changed = False
            
            # Update name, display_name, and style_type if they changed
            new_display_name = drive_data.get("display_name")
            if existing.name != drive_data["name"] or existing.style_type != drive_data["style_type"] or existing.display_name != new_display_name:
                existing.name = drive_data["name"]
                existing.display_name = new_display_name
                existing.style_type = drive_data["style_type"]
                changed = True
            
            # Reactivate if it was deprecated (drive came back to the list)
            if existing.is_deprecated:
                existing.is_deprecated = False
                log_info(LogTags.DRIVES, f"Reactivating previously deprecated drive: {existing.name}")
                reactivated_count += 1
                changed = True
                newly_listed.append((drive_id, existing.display_name or existing.name))
            
            if changed:
                updated_count += 1
    
    # Mark preset drives as deprecated if they're no longer in the JSON file
    # (Custom drives are never marked as deprecated)
    deprecated_count = 0
    
    # Get all preset drives that are not already deprecated
    all_preset_drives = db.query(Drive).filter(
        Drive.is_custom == False,
        Drive.is_deprecated == False
    ).all()
    
    log_info(LogTags.DRIVES, f"Checking {len(all_preset_drives)} preset drives against {len(preset_drive_ids)} drives from source")
    
    obsolete_drives = [d for d in all_preset_drives if d.drive_id not in preset_drive_ids]
    
    for drive in obsolete_drives:
        log_warning(LogTags.DRIVES, f"Marking preset drive as deprecated: {drive.name} ({drive.drive_id})")
        drive.is_deprecated = True
        deprecated_count += 1

    if had_presets and newly_listed:
        record_new_drives(db, "poster", [drive_id for drive_id, _ in newly_listed])
        log_info(LogTags.DRIVES, f"Flagged {len(newly_listed)} new poster drive(s) for the sidebar: {', '.join(name for _, name in newly_listed)}")
    if obsolete_drives:
        forget_new_drives(db, "poster", [d.drive_id for d in obsolete_drives])

    db.commit()
    
    log_info(LogTags.DRIVES, f"Sync complete: {added_count} added, {updated_count} updated, {deprecated_count} deprecated, {reactivated_count} reactivated")
    log_info(LogTags.DRIVES, f"Total in source: {total_drives_in_source}, Total in DB: {db.query(Drive).count()} (including custom)")
    
    return {
        "success": True, 
        "added": added_count, 
        "updated": updated_count, 
        "deprecated": deprecated_count,
        "reactivated": reactivated_count
    }
