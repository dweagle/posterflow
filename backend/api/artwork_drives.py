from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func
from sqlalchemy.orm import Session
from typing import List, Dict, Any, Literal, Optional
from uuid import uuid4
import traceback
import shutil
import json
import threading
from pydantic import BaseModel, ConfigDict, field_validator
from datetime import datetime

from database import get_db
from models.artwork_drive import ArtworkDrive, ARTWORK_TYPES, ARTWORK_TYPE_SUBFOLDERS, ITEM_ARTWORK_TYPES
from models.artwork import Artwork
from models.job import Job, JOB_STATUS_PENDING, JOB_STATUSES_ACTIVE, JOB_TYPE_ARTWORK_SYNC, all_drives_target
from models.setting import get_setting, upsert_setting
from core.logging import LogTags, log_info, log_warning, log_error, log_user_action
from core.job_queue import job_queue
from services.artwork_drive_loader import get_artwork_drive_descriptions, load_artwork_drives_data
from services.new_drives import forget_new_drives, record_new_drives
from services.artwork_sync import ArtworkSyncService, scan_artwork_keys
from services.sync_base import clear_drive_sync_counters, drive_has_sync_counters
from modules.artwork_sync import run_artwork_sync_task
from modules.sync import run_sync_all_task
from util.api_models import AnswerModel
from util.drive_priority import restore_drive_position, stash_drive_position

router = APIRouter(prefix="/api/artwork-drives", tags=["artwork-drives"])

SETTING_ARTWORK_DRIVE_PRIORITY = "artwork_drive_priority"
SETTING_ARTWORK_DRIVE_PRIORITY_REMOVED = "artwork_drive_priority_removed"

# Serializes read-modify-write of the artwork priority blob; must be held across the commit
_ARTWORK_PRIORITY_LOCK = threading.Lock()


ArtworkTypeName = Literal[*ARTWORK_TYPES]


class ArtworkDriveSchema(AnswerModel):
    id: int
    name: str
    display_name: str | None = None
    drive_id: str
    description: str | None = None
    subscribed: bool
    sync_enabled: bool
    priority: int
    synced_types: list[ArtworkTypeName] = list(ITEM_ARTWORK_TYPES)
    custom_path: str | None
    is_custom: bool
    is_deprecated: bool
    last_synced: datetime | None
    last_rename_processed: datetime | None = None
    sync_file_count: int = 0
    last_files_transferred: int = 0
    artwork_count: int = 0
    logo_count: int = 0
    background_count: int = 0
    squareart_count: int = 0
    card_count: int = 0

    @field_validator('synced_types', mode='before')
    @classmethod
    def split_synced_types(cls, value: Any) -> List[str]:
        """The column stores CSV; the API speaks lists. Mirrors ArtworkDrive.synced_type_list."""
        if isinstance(value, str):
            picked = {t.strip() for t in value.split(',') if t.strip()}
            return [t for t in ARTWORK_TYPES if t in picked] or list(ITEM_ARTWORK_TYPES)
        return value

    model_config = ConfigDict(from_attributes=True)


class ArtworkDriveUpdateRequest(BaseModel):
    priority: int | None = None
    custom_path: str | None = None
    subscribed: bool | None = None
    sync_enabled: bool | None = None
    drive_id: str | None = None
    synced_types: List[str] | None = None


class CustomArtworkDriveRequest(BaseModel):
    name: str
    drive_id: str | None = None
    custom_path: str | None = None
    priority: int = 0
    subscribed: bool = True
    sync_enabled: bool = True
    synced_types: List[str] | None = None


class ArtworkSubscribeRequest(BaseModel):
    synced_types: List[str] | None = None


class ArtworkDrivePriorityRequest(BaseModel):
    drive_ids: List[int]


class ArtworkDriveSubscribed(BaseModel):
    message: str
    drive: ArtworkDriveSchema
    added_to_priority: bool
    restored_to_priority: bool
    scan_job_id: int | None
    removed_types: list[ArtworkTypeName]
    files_deleted: int
    records_deleted: int


class ArtworkDriveUnsubscribed(BaseModel):
    message: str
    drive: ArtworkDriveSchema
    removed_from_priority: bool


class ArtworkDriveDeleted(BaseModel):
    message: str
    artwork_records_deleted: int
    files_deleted: bool


class ArtworkDrivesReloaded(BaseModel):
    success: Literal[True]
    added: int
    updated: int
    deprecated: int
    reactivated: int
    file_counts_updated: int


class ArtworkDrivesReloadFailed(BaseModel):
    success: Literal[False]
    error: str


class ArtworkFilesCounted(BaseModel):
    success: bool
    drives_checked: int
    total_files: int


class ArtworkSyncStarted(BaseModel):
    job_id: int
    message: str


class ArtworkDrivePriority(BaseModel):
    drive_ids: list[int]


class ArtworkDrivePrioritySaved(BaseModel):
    success: bool


@router.get("/", response_model=List[ArtworkDriveSchema])
def list_artwork_drives(db: Session = Depends(get_db)) -> List[ArtworkDriveSchema]:
    """List all artwork drives, highest priority first. Loads presets if the table is empty."""
    drives = db.query(ArtworkDrive).order_by(ArtworkDrive.priority.desc(), ArtworkDrive.name).all()

    if not drives:
        log_info(LogTags.STARTUP, "No artwork drives in database, loading from artwork_drives.json")
        load_artwork_drives_from_json(db, load_artwork_drives_data())
        drives = db.query(ArtworkDrive).order_by(ArtworkDrive.priority.desc(), ArtworkDrive.name).all()

    descriptions = get_artwork_drive_descriptions()

    # Indexed asset counts per drive, grouped by artwork_type, in one aggregate query.
    type_counts: Dict[str, Dict[str, int]] = {}
    for drive_id, artwork_type, count in (
        db.query(Artwork.artwork_drive_id, Artwork.artwork_type, func.count(Artwork.id))
        .group_by(Artwork.artwork_drive_id, Artwork.artwork_type)
        .all()
    ):
        type_counts.setdefault(drive_id, {})[artwork_type] = count

    # Self-heal: a folder removed by hand, then its rows dropped by Database cleanup, leaves the
    # old counters behind. One stat per such drive puts it back to "Not synced yet".
    healed = []
    result = []
    for drive in drives:
        counts = type_counts.get(drive.drive_id, {})
        logo = counts.get('logo', 0)
        background = counts.get('background', 0)
        squareart = counts.get('squareart', 0)
        card = counts.get('card', 0)
        if drive_has_sync_counters(drive) and not (logo + background + squareart + card) and not drive.get_local_path(validate=False).exists():
            clear_drive_sync_counters(drive)
            healed.append(drive.name)
        drive_dict = {
            'id': drive.id,
            'name': drive.name,
            'display_name': drive.display_name,
            'drive_id': drive.drive_id,
            'description': descriptions.get(drive.drive_id),
            'subscribed': drive.subscribed,
            'sync_enabled': drive.sync_enabled,
            'priority': drive.priority,
            'synced_types': drive.synced_type_list,
            'custom_path': drive.custom_path,
            'is_custom': drive.is_custom,
            'is_deprecated': drive.is_deprecated,
            'last_synced': drive.last_synced,
            'last_rename_processed': drive.last_rename_processed,
            'sync_file_count': drive.sync_file_count,
            'last_files_transferred': drive.last_files_transferred,
            'artwork_count': logo + background + squareart + card,
            'logo_count': logo,
            'background_count': background,
            'squareart_count': squareart,
            'card_count': card,
        }
        result.append(ArtworkDriveSchema(**drive_dict))

    if healed:
        db.commit()
        log_info(LogTags.DRIVES, f"Cleared stale sync counters for {len(healed)} artwork drive(s) with no folder and no index rows: {', '.join(healed)}")

    return result


def _normalize_synced_types(types: List[str] | None) -> List[str]:
    """Validate a requested type selection into canonical order. At least one is required —
    a drive that syncs nothing should be unsubscribed, not silently empty."""
    if types is None:
        return list(ITEM_ARTWORK_TYPES)
    picked = {str(t).strip().lower() for t in types if str(t).strip()}
    unknown = picked - set(ARTWORK_TYPES)
    if unknown:
        raise HTTPException(status_code=400, detail=f"Unknown artwork type(s): {', '.join(sorted(unknown))}")
    selected = [t for t in ARTWORK_TYPES if t in picked]
    if not selected:
        raise HTTPException(status_code=400, detail="Select at least one artwork type")
    return selected


def _apply_synced_types(db: Session, drive: ArtworkDrive, types: List[str]) -> Dict[str, Any]:
    """Set a drive's artwork types and clear out any type it just dropped.

    rclone can't do the cleanup itself: excluded paths are invisible to the transfer, so the
    files it stops pulling would sit on disk indexed forever. Delete the subfolder and its rows
    here instead, while we still know which types went away.
    """
    previous = set(drive.synced_type_list)
    removed = [t for t in ARTWORK_TYPES if t in previous and t not in set(types)]
    drive.synced_types = ",".join(types)

    if not removed:
        return {"removed_types": [], "files_deleted": 0, "records_deleted": 0}

    local_root = drive.get_local_path(validate=False)
    files_deleted = 0
    for artwork_type in removed:
        folder = local_root / ARTWORK_TYPE_SUBFOLDERS[artwork_type]
        if not folder.exists():
            continue
        try:
            files_deleted += sum(1 for f in folder.rglob('*') if f.is_file())
            shutil.rmtree(folder)
            log_info(LogTags.DRIVES, f"Removed {artwork_type} folder for '{drive.name}': {folder}", drive=drive.name)
        except Exception as e:
            log_error(LogTags.DRIVES, f"Failed to remove {folder}: {e}\n{traceback.format_exc()}", drive=drive.name)

    records_deleted = (
        db.query(Artwork)
        .filter(Artwork.artwork_drive_id == drive.drive_id, Artwork.artwork_type.in_(removed))
        .delete(synchronize_session=False)
    )
    drive.sync_file_count = max((drive.sync_file_count or 0) - files_deleted, 0)
    log_info(
        LogTags.DRIVES,
        f"Artwork drive '{drive.name}' dropped {', '.join(removed)}: {files_deleted} file(s), {records_deleted} record(s) removed",
        drive=drive.name,
    )
    return {"removed_types": removed, "files_deleted": files_deleted, "records_deleted": records_deleted}


def _load_removed_artwork_priority_map(db: Session) -> Dict[str, int]:
    """Load temporarily removed artwork drive positions keyed by drive id."""
    setting = get_setting(db, SETTING_ARTWORK_DRIVE_PRIORITY_REMOVED)
    if not setting or not setting.value:
        return {}

    try:
        removed_data = json.loads(setting.value)
    except json.JSONDecodeError:
        log_warning(LogTags.DRIVES, "Skipping removed artwork-priority restore due to invalid JSON")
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


def _save_removed_artwork_priority_map(db: Session, removed_map: Dict[str, int]) -> None:
    """Persist removed artwork drive positions for future resubscribe restores."""
    upsert_setting(db, SETTING_ARTWORK_DRIVE_PRIORITY_REMOVED, json.dumps(removed_map))


def _prune_artwork_drive_from_priority(db: Session, drive_id: int) -> bool:
    """Remove an artwork drive from artwork priority, remembering where it sat."""
    setting = get_setting(db, SETTING_ARTWORK_DRIVE_PRIORITY)
    if not setting or not setting.value:
        return False

    try:
        data = json.loads(setting.value)
    except json.JSONDecodeError:
        log_warning(LogTags.DRIVES, "Skipping artwork priority prune due to invalid artwork_drive_priority JSON")
        return False

    drive_ids = data.get("drive_ids", [])
    if not isinstance(drive_ids, list):
        return False

    new_ids, new_map, removed = stash_drive_position(drive_ids, _load_removed_artwork_priority_map(db), drive_id)
    if not removed:
        return False

    data["drive_ids"] = new_ids
    upsert_setting(db, SETTING_ARTWORK_DRIVE_PRIORITY, json.dumps(data))
    _save_removed_artwork_priority_map(db, new_map)
    return True


def _restore_artwork_drive_to_priority(db: Session, drive_id: int) -> bool:
    """Reinsert a previously-pruned artwork drive at its remembered position."""
    removed_map = _load_removed_artwork_priority_map(db)
    if str(drive_id) not in removed_map:
        return False

    setting = get_setting(db, SETTING_ARTWORK_DRIVE_PRIORITY)
    data: Dict[str, Any] = {}
    if setting and setting.value:
        try:
            data = json.loads(setting.value)
        except json.JSONDecodeError:
            log_warning(LogTags.DRIVES, "Skipping artwork priority restore due to invalid artwork_drive_priority JSON")
            return False

    drive_ids = data.get("drive_ids", [])
    if not isinstance(drive_ids, list):
        drive_ids = []

    new_ids, new_map, restored = restore_drive_position(drive_ids, removed_map, drive_id)
    if restored:
        data["drive_ids"] = new_ids
        upsert_setting(db, SETTING_ARTWORK_DRIVE_PRIORITY, json.dumps(data))
    if new_map != removed_map:
        _save_removed_artwork_priority_map(db, new_map)
    return restored


def _append_artwork_drive_to_priority(db: Session, drive_id: int) -> bool:
    """Append an artwork drive to the bottom of artwork priority if not already present."""
    setting = get_setting(db, SETTING_ARTWORK_DRIVE_PRIORITY)
    data: Dict[str, Any] = {}
    if setting and setting.value:
        try:
            data = json.loads(setting.value)
        except json.JSONDecodeError:
            data = {}
    drive_ids = data.get("drive_ids", [])
    if not isinstance(drive_ids, list):
        drive_ids = []
    if any(str(existing_id) == str(drive_id) for existing_id in drive_ids):
        return False
    drive_ids.append(drive_id)
    data["drive_ids"] = drive_ids
    upsert_setting(db, SETTING_ARTWORK_DRIVE_PRIORITY, json.dumps(data))
    return True


@router.post("/{drive_id}/subscribe")
def subscribe_artwork_drive(
    drive_id: int,
    add_to_priority: bool = False,
    request: ArtworkSubscribeRequest | None = None,
    db: Session = Depends(get_db),
) -> ArtworkDriveSubscribed:
    """Subscribe to an artwork drive for syncing, optionally limiting which artwork types it pulls."""

    drive = db.query(ArtworkDrive).filter(ArtworkDrive.id == drive_id).first()
    if not drive:
        raise HTTPException(status_code=404, detail="Artwork drive not found")

    drive.subscribed = True
    forget_new_drives(db, "artwork", [drive.drive_id])
    # No explicit selection (bulk subscribe) keeps what the drive already had, so a re-subscribe
    # doesn't quietly re-download types the user turned off earlier.
    requested_types = request.synced_types if request else None
    selected_types = _normalize_synced_types(requested_types) if requested_types else drive.synced_type_list
    cleanup = _apply_synced_types(db, drive, selected_types)
    with _ARTWORK_PRIORITY_LOCK:
        restored_to_priority = _restore_artwork_drive_to_priority(db, drive.id)
        added_to_priority = False
        if add_to_priority and not restored_to_priority:
            added_to_priority = _append_artwork_drive_to_priority(db, drive.id)
        db.commit()
    db.refresh(drive)

    narrower = not set(ITEM_ARTWORK_TYPES) <= set(selected_types)
    types_note = "" if selected_types == list(ITEM_ARTWORK_TYPES) else f" ({', '.join(selected_types)}{' only' if narrower else ''})"
    priority_note = ""
    if restored_to_priority:
        priority_note = " (restored to artwork priority)"
    elif added_to_priority:
        priority_note = " (added to artwork priority)"
    log_user_action(f"Subscribed to artwork drive: {drive.name}{types_note}{priority_note}")

    # Auto-scan the local folder for drives with GDrive sync disabled, so files already on
    # disk are indexed immediately after subscribe (mirrors poster subscribe behaviour).
    scan_job_id: Optional[int] = None
    if not drive.sync_enabled:
        captured_drive_id = drive.id
        scan_job = Job(
            job_type=JOB_TYPE_ARTWORK_SYNC,
            target=drive.name,
            status=JOB_STATUS_PENDING,
            progress=0,
            message=f"Queued initial scan for {drive.name}",
        )
        db.add(scan_job)
        db.commit()
        db.refresh(scan_job)
        scan_job_id = scan_job.id
        log_info(LogTags.JOB, f"Auto-scan queued for local-only artwork drive '{drive.name}'", drive=drive.name, job_id=scan_job_id)
        job_queue.submit(run_artwork_sync_task, scan_job_id, scan_job_id, f"Starting initial scan of {drive.name}", captured_drive_id, db=db)

    return ArtworkDriveSubscribed(
        message=f"Subscribed to {drive.name}",
        drive=ArtworkDriveSchema.model_validate(drive),
        added_to_priority=added_to_priority,
        restored_to_priority=restored_to_priority,
        scan_job_id=scan_job_id,
        **cleanup,
    )


@router.post("/{drive_id}/unsubscribe")
def unsubscribe_artwork_drive(drive_id: int, db: Session = Depends(get_db)) -> ArtworkDriveUnsubscribed:
    """Unsubscribe from an artwork drive, pruning it from artwork priority (position stashed)."""
    drive = db.query(ArtworkDrive).filter(ArtworkDrive.id == drive_id).first()
    if not drive:
        raise HTTPException(status_code=404, detail="Artwork drive not found")

    drive.subscribed = False
    with _ARTWORK_PRIORITY_LOCK:
        removed_from_priority = _prune_artwork_drive_from_priority(db, drive.id)
        db.commit()
    db.refresh(drive)

    log_user_action(
        f"Unsubscribed from artwork drive: {drive.name}"
        + (" (removed from artwork priority)" if removed_from_priority else "")
    )
    return ArtworkDriveUnsubscribed(
        message=f"Unsubscribed from {drive.name}",
        drive=ArtworkDriveSchema.model_validate(drive),
        removed_from_priority=removed_from_priority,
    )


@router.patch("/{drive_id}", response_model=ArtworkDriveSchema)
def update_artwork_drive(drive_id: int, request: ArtworkDriveUpdateRequest, db: Session = Depends(get_db)) -> ArtworkDriveSchema:
    """Update artwork drive settings (priority, custom path, sync inclusion)."""
    drive = db.query(ArtworkDrive).filter(ArtworkDrive.id == drive_id).first()
    if not drive:
        raise HTTPException(status_code=404, detail="Artwork drive not found")

    changes = []
    if request.priority is not None:
        drive.priority = request.priority
        changes.append(f"priority={request.priority}")

    if 'custom_path' in request.model_fields_set:
        drive.custom_path = request.custom_path or None
        changes.append(f"custom_path={request.custom_path}")

    if request.subscribed is not None:
        if not drive.is_custom:
            raise HTTPException(status_code=400, detail="Sync inclusion can only be changed here for custom drives")
        drive.subscribed = request.subscribed
        changes.append(f"subscribed={request.subscribed}")

    if request.sync_enabled is not None:
        drive.sync_enabled = request.sync_enabled
        changes.append(f"sync_enabled={request.sync_enabled}")

    if request.synced_types is not None:
        selected_types = _normalize_synced_types(request.synced_types)
        cleanup = _apply_synced_types(db, drive, selected_types)
        changes.append(f"synced_types={','.join(selected_types)}")
        if cleanup["removed_types"]:
            changes.append(f"dropped {cleanup['files_deleted']} file(s) for {', '.join(cleanup['removed_types'])}")

    if request.drive_id is not None:
        if not drive.is_custom:
            raise HTTPException(status_code=400, detail="Google Drive ID can only be changed for custom drives")
        requested_drive_id = request.drive_id.strip() or f"manual-{uuid4()}"
        if requested_drive_id != drive.drive_id:
            existing = db.query(ArtworkDrive).filter(ArtworkDrive.drive_id == requested_drive_id).first()
            if existing:
                raise HTTPException(status_code=400, detail="Drive ID already exists")
            drive.drive_id = requested_drive_id
            changes.append(f"drive_id={requested_drive_id}")

    db.commit()
    db.refresh(drive)

    if changes:
        log_user_action(f"Updated artwork drive '{drive.name}': {', '.join(changes)}")

    return ArtworkDriveSchema.model_validate(drive)


@router.post("/custom", response_model=ArtworkDriveSchema)
def create_custom_artwork_drive(request: CustomArtworkDriveRequest, db: Session = Depends(get_db)) -> ArtworkDriveSchema:
    """Create a custom user artwork drive."""
    drive_id = (request.drive_id or "").strip() or f"manual-{uuid4()}"

    existing = db.query(ArtworkDrive).filter(ArtworkDrive.drive_id == drive_id).first()
    if existing:
        raise HTTPException(status_code=400, detail="Drive ID already exists")

    drive = ArtworkDrive(
        name=request.name,
        drive_id=drive_id,
        custom_path=request.custom_path,
        priority=request.priority,
        is_custom=True,
        subscribed=request.subscribed,
        sync_enabled=request.sync_enabled,
        synced_types=",".join(_normalize_synced_types(request.synced_types)),
    )
    db.add(drive)
    db.commit()
    db.refresh(drive)

    log_user_action(f"Created custom artwork drive: {drive.name} - Drive ID: {drive.drive_id}")
    return ArtworkDriveSchema.model_validate(drive)


@router.delete("/{drive_id}")
def delete_artwork_drive(
    drive_id: int,
    delete_files: bool = False,
    confirm: bool = False,
    db: Session = Depends(get_db),
) -> ArtworkDriveDeleted:
    """Delete a custom or deprecated artwork drive, optionally removing its files."""
    if not confirm:
        raise HTTPException(status_code=400, detail="Must pass confirm=true to delete artwork drive")

    drive = db.query(ArtworkDrive).filter(ArtworkDrive.id == drive_id).first()
    if not drive:
        raise HTTPException(status_code=404, detail="Artwork drive not found")

    if not drive.is_custom and not drive.is_deprecated:
        raise HTTPException(status_code=400, detail="Cannot delete active preset artwork drives. Only custom or deprecated drives can be deleted.")

    drive_name = drive.name
    folder_path = drive.get_local_path(validate=False)

    files_deleted = False
    if delete_files and folder_path.exists():
        try:
            shutil.rmtree(folder_path)
            files_deleted = True
            log_info(LogTags.DRIVES, f"Deleted artwork folder: {folder_path}")
        except Exception as e:
            log_error(LogTags.DRIVES, f"Failed to delete artwork folder {folder_path}: {e}\n{traceback.format_exc()}")

    # Remove indexed artwork rows for this drive.
    artwork_records = db.query(Artwork).filter(Artwork.artwork_drive_id == drive.drive_id).count()
    if artwork_records:
        db.query(Artwork).filter(Artwork.artwork_drive_id == drive.drive_id).delete(synchronize_session=False)

    db.delete(drive)
    with _ARTWORK_PRIORITY_LOCK:
        removed_from_priority = _prune_artwork_drive_from_priority(db, drive.id)
        db.commit()

    log_message = f"Deleted artwork drive: {drive_name} ({artwork_records} artwork records)" + (" and files" if files_deleted else "")
    if removed_from_priority:
        log_message += " (removed from artwork priority)"
    log_user_action(log_message)
    return ArtworkDriveDeleted(message=f"Deleted {drive_name}", artwork_records_deleted=artwork_records, files_deleted=files_deleted)


@router.post("/reload")
def reload_artwork_drives(db: Session = Depends(get_db)) -> ArtworkDrivesReloaded | ArtworkDrivesReloadFailed:
    """Reload artwork drives from remote/cache/bundled source, adding new and refreshing counts."""
    log_user_action("Reloading artwork drives from source...")
    try:
        result = load_artwork_drives_from_json(db, load_artwork_drives_data())
        if not result["success"]:
            return ArtworkDrivesReloadFailed(success=False, error=result["error"])
        count_result = refresh_artwork_counts(db)
        return ArtworkDrivesReloaded(**result, file_counts_updated=count_result.drives_checked)
    except Exception as e:
        log_error(LogTags.DRIVES, f"Failed to reload artwork drives: {e}\n{traceback.format_exc()}")
        return ArtworkDrivesReloadFailed(success=False, error=str(e))


def refresh_artwork_drive_counters(db: Session, drives: List[ArtworkDrive], reindex: bool = False) -> Dict[str, int]:
    """Recount each drive's files on disk into sync_file_count; ``reindex`` (the Reload button)
    also upserts the Artwork rows. A drive with no folder and no index rows has nothing synced
    any more, so all its counters clear and the card reads "Not synced yet". The caller commits."""
    row_counts = dict(
        db.query(Artwork.artwork_drive_id, func.count(Artwork.id)).group_by(Artwork.artwork_drive_id).all()
    )
    service = ArtworkSyncService(db)
    drives_checked = 0
    total_files = 0
    for drive in drives:
        try:
            folder = drive.get_local_path(validate=False)
            if not row_counts.get(drive.drive_id) and not folder.exists():
                clear_drive_sync_counters(drive)
            elif reindex:
                drive.sync_file_count = service._index_artwork(drive)["total"]
            else:
                # listings only: counts without stat calls and never touches the rows
                drive.sync_file_count = len(scan_artwork_keys(folder, drive.synced_type_list)) if folder.exists() else 0
            total_files += drive.sync_file_count or 0
            drives_checked += 1
        except Exception as e:
            log_error(LogTags.DRIVES, f"Error indexing artwork files for {drive.name}: {e}")
    return {"drives_checked": drives_checked, "total_files": total_files}


@router.post("/refresh-counts")
def refresh_artwork_counts(db: Session = Depends(get_db)) -> ArtworkFilesCounted:
    """Re-index all artwork drives from disk (rescan subfolders, upsert the assets table)."""
    counts = refresh_artwork_drive_counters(db, db.query(ArtworkDrive).all(), reindex=True)
    db.commit()
    log_info(LogTags.DRIVES, f"Artwork drives re-indexed: {counts['drives_checked']} drives, {counts['total_files']} files")
    return ArtworkFilesCounted(success=True, **counts)


@router.post("/{drive_id}/sync")
def sync_artwork_drive(drive_id: int, db: Session = Depends(get_db)) -> ArtworkSyncStarted:
    """Start a sync job for a single artwork drive."""

    drive = db.query(ArtworkDrive).filter(ArtworkDrive.id == drive_id).first()
    if not drive:
        raise HTTPException(status_code=404, detail="Artwork drive not found")
    if not drive.subscribed:
        raise HTTPException(status_code=400, detail="Artwork drive not subscribed")

    existing = db.query(Job).filter(Job.job_type == JOB_TYPE_ARTWORK_SYNC, Job.target == drive.name, Job.status.in_(JOB_STATUSES_ACTIVE)).first()
    if existing:
        log_warning(LogTags.JOB, f"Duplicate artwork sync for '{drive.name}' (job {existing.id})")

    job = Job(job_type=JOB_TYPE_ARTWORK_SYNC, target=drive.name, status=JOB_STATUS_PENDING, progress=0, message=f"Queued artwork sync for {drive.name}")
    db.add(job)
    db.commit()
    db.refresh(job)

    captured_drive_id = drive.id
    job_id = job.id
    log_user_action(f"Artwork sync requested for '{drive.name}'")
    job_queue.submit(run_artwork_sync_task, job_id, job_id, f"Starting artwork sync of {drive.name}", captured_drive_id, db=db)
    return ArtworkSyncStarted(job_id=job_id, message=f"Sync started for {drive.name}")


@router.post("/sync-all")
def sync_all_artwork_drives(db: Session = Depends(get_db)) -> ArtworkSyncStarted:
    """Start a sync job for all subscribed artwork drives."""

    drives = db.query(ArtworkDrive).filter(ArtworkDrive.subscribed == True).all()
    if not drives:
        raise HTTPException(status_code=400, detail="No subscribed artwork drives found")

    job = Job(
        job_type=JOB_TYPE_ARTWORK_SYNC,
        target=all_drives_target(len(drives)),
        status=JOB_STATUS_PENDING,
        progress=0,
        message=f"Queued artwork sync for {len(drives)} drives",
    )
    db.add(job)
    db.commit()
    db.refresh(job)

    job_id = job.id
    log_user_action(f"Artwork Sync All requested for {len(drives)} drives")
    job_queue.submit(run_sync_all_task, job_id, job_id, f"Starting artwork sync of {len(drives)} drives", sync_posters=False, sync_artwork=True, db=db)
    return ArtworkSyncStarted(job_id=job_id, message=f"Sync started for {len(drives)} artwork drives")


@router.get("/priority")
def get_artwork_drive_priority(db: Session = Depends(get_db)) -> ArtworkDrivePriority:
    """Get the artwork drive priority order (list of artwork drive ids, highest priority first)."""
    setting = get_setting(db, SETTING_ARTWORK_DRIVE_PRIORITY)
    if setting and setting.value:
        try:
            data = json.loads(setting.value)
            return ArtworkDrivePriority(drive_ids=data.get("drive_ids", []))
        except json.JSONDecodeError:
            log_warning(LogTags.DRIVES, "Invalid artwork_drive_priority JSON; returning empty order")
    return ArtworkDrivePriority(drive_ids=[])


@router.post("/priority")
def save_artwork_drive_priority(priority: ArtworkDrivePriorityRequest, db: Session = Depends(get_db)) -> ArtworkDrivePrioritySaved:
    """Save the artwork drive priority order."""
    try:
        with _ARTWORK_PRIORITY_LOCK:
            upsert_setting(db, SETTING_ARTWORK_DRIVE_PRIORITY, json.dumps({"drive_ids": priority.drive_ids}))
            # A manual reorder defines a fresh order — stale stashed positions no longer apply
            _save_removed_artwork_priority_map(db, {})
            db.commit()
        log_user_action(f"Updated artwork drive priority: {len(priority.drive_ids)} drives")
        return ArtworkDrivePrioritySaved(success=True)
    except Exception as e:
        db.rollback()
        log_error(LogTags.DRIVES, f"Error saving artwork drive priority: {e}\n{traceback.format_exc()}")
        raise HTTPException(status_code=500, detail="Error saving artwork drive priority")


def load_artwork_drives_from_json(db: Session, drives_data: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """
    Sync preset artwork drives into the database: add new, update changed, mark deprecated.
    Custom drives (is_custom=True) are never marked as deprecated.
    """
    if drives_data is None:
        return {"success": False, "error": "No artwork drives data provided."}

    preset_drive_ids = set()
    added_count = 0
    updated_count = 0
    reactivated_count = 0

    # Only flag "new" drives once the list has been seeded; a fresh install's first load is not news.
    had_presets = db.query(ArtworkDrive.id).filter(ArtworkDrive.is_custom == False).first() is not None
    newly_listed: List[tuple[str, str]] = []

    for drive_data in drives_data.get("drives", []):
        drive_id = drive_data["drive_id"]
        preset_drive_ids.add(drive_id)

        existing = db.query(ArtworkDrive).filter(ArtworkDrive.drive_id == drive_id).first()
        if not existing:
            db.add(ArtworkDrive(
                name=drive_data["name"],
                display_name=drive_data.get("display_name"),
                drive_id=drive_id,
                subscribed=False,
                is_custom=False,
                is_deprecated=False,
            ))
            added_count += 1
            newly_listed.append((drive_id, drive_data.get("display_name") or drive_data["name"]))
        else:
            changed = False
            new_display_name = drive_data.get("display_name")
            if existing.name != drive_data["name"] or existing.display_name != new_display_name:
                existing.name = drive_data["name"]
                existing.display_name = new_display_name
                changed = True
            if existing.is_deprecated:
                existing.is_deprecated = False
                reactivated_count += 1
                changed = True
                newly_listed.append((drive_id, existing.display_name or existing.name))
            if changed:
                updated_count += 1

    deprecated_count = 0
    all_preset_drives = db.query(ArtworkDrive).filter(
        ArtworkDrive.is_custom == False,
        ArtworkDrive.is_deprecated == False,
    ).all()
    obsolete_ids: List[str] = []
    for drive in all_preset_drives:
        if drive.drive_id not in preset_drive_ids:
            log_warning(LogTags.DRIVES, f"Marking preset artwork drive as deprecated: {drive.name}")
            drive.is_deprecated = True
            deprecated_count += 1
            obsolete_ids.append(drive.drive_id)

    if had_presets and newly_listed:
        record_new_drives(db, "artwork", [drive_id for drive_id, _ in newly_listed])
        log_info(LogTags.DRIVES, f"Flagged {len(newly_listed)} new artwork drive(s) for the sidebar: {', '.join(name for _, name in newly_listed)}")
    if obsolete_ids:
        forget_new_drives(db, "artwork", obsolete_ids)

    db.commit()

    log_info(LogTags.DRIVES, f"Artwork drive sync complete: {added_count} added, {updated_count} updated, {deprecated_count} deprecated, {reactivated_count} reactivated")
    return {
        "success": True,
        "added": added_count,
        "updated": updated_count,
        "deprecated": deprecated_count,
        "reactivated": reactivated_count,
    }
