from fastapi import APIRouter, Depends, HTTPException, UploadFile, File
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, Response
from sqlalchemy.orm import Session
from typing import Any, Callable, Dict, Optional, List
from pydantic import BaseModel, Field
import io
import traceback
import os
import json
from PIL import Image, UnidentifiedImageError
import re
import unicodedata
import requests as http_requests
from pathlib import Path
import threading
from datetime import datetime, timezone
from difflib import SequenceMatcher

from database import get_db
from core.config import running_in_container
from core.job_queue import job_queue
from core.logging import LogTags, log_warning, log_error, log_user_action, log_info
from models.job import (
    Job,
    JOB_TYPE_POSTER_WORKFLOW,
    JOB_STATUS_PENDING,
    JOB_STATUSES_ACTIVE,
    create_job,
    JOB_TYPE_POSTER_RENAMER,
    JOB_TYPE_BORDER_REPLACER,
    JOB_TYPE_UNMATCHED_DETECTION,
    JOB_TYPE_MATCH_REPORT,
    JOB_STATUS_COMPLETED,
    format_start_message,
)
from models.drive import Drive
from models.manual_media import ManualMediaEntry
from models.poster import Poster
from models.setting import get_setting, upsert_setting
from services.rejected_keys import note_tmdb_response
from util.image_types import POSTER_EXTENSIONS
from util.poster_settings import (
    DEFAULT_POSTER_DESTINATION,
    SETTING_POSTER_DESTINATION,
    get_poster_destination,
)
from models.workflow import (
    Workflow,
    list_workflows,
    get_workflow,
    get_workflow_config,
    default_flow_config,
)
from modules.renamer import run_rename_background_job
from modules.border import run_border_replacer_background_job
from modules.unmatched import run_unmatched_detection_background_job
from modules.match_report import item_label as match_report_label, run_match_report_background_job
from services.match_report_store import get_report as get_stored_match_report
from modules.flow import run_flow_background_job
from services.unmatched_assets import UnmatchedAssetsService
from services.border_replacer import (
    BUNDLED_OVERLAY_DIR,
    USER_OVERLAY_DIR,
    resolve_overlay_path,
    _render_bordered_image,
    _rounded_box_mask,
    _hex_to_rgb,
)

router = APIRouter(prefix="/api/posterflow", tags=["poster-manager"])

SETTING_POSTER_ACTION_TYPE = "poster_action_type"
SETTING_POSTER_ASSET_FOLDERS = "poster_asset_folders"
SETTING_POSTER_RENAMER_STATS = "poster_renamer_stats"
SETTING_POSTER_DRIVE_PRIORITY = "poster_drive_priority"
SETTING_AUTO_RUN_BORDER = "auto_run_border"
SETTING_AUTO_RUN_CLEANUP = "auto_run_cleanup"
SETTING_CLEANUP_DELETE_UNKNOWN = "cleanup_delete_unknown"
SETTING_BORDER_REPLACER_MODE = "border_replacer_mode"
SETTING_POSTER_FLOW_CONFIG = "poster_flow_config"
SETTING_TMDB_API_KEY = "tmdb_api_key"

# Global lock to prevent multiple flow executions
_flow_lock = threading.Lock()
_flow_running = False
_flow_started_at = None


def job_started_response(
    job_id: int,
    message: str,
    include_status: bool = True,
    status: str = "pending",
) -> Dict[str, Any]:
    response: Dict[str, Any] = {
        "success": True,
        "job_id": job_id,
        "message": message,
    }
    if include_status:
        response["status"] = status
    return response


def log_job_queued(tag: str, label: str, job_id: int, suffix: str = "") -> None:
    log_info(tag, f"{label} queued in background (Job ID: {job_id}{suffix})")


def _require_existing_path(
    path: str,
    missing_detail: str,
    exists_check: Optional[Callable[[str], bool]] = None,
) -> None:
    checker = exists_check or os.path.exists
    if not checker(path):
        raise HTTPException(status_code=400, detail=missing_detail)


class PosterConfig(BaseModel):
    """Configuration for poster renaming."""
    destination: Optional[str] = None
    destination_dir: Optional[str] = None
    action_type: Optional[str] = "copy"
    asset_folders: Optional[bool] = True
    dry_run: Optional[bool] = False
    match_threshold: Optional[float] = 0.8
    # Per-run asset-cleanup overrides; None falls back to the persisted toggle.
    run_cleanup: Optional[bool] = None
    cleanup_delete_unknown: Optional[bool] = None


class RenameRequestPayload(BaseModel):
    """Payload wrapper for rename requests."""
    config: PosterConfig


class BorderReplacerRunRequest(BaseModel):
    """Payload for border replacer runs."""
    dry_run: bool = False
    mode: Optional[str] = None


class DrivePriority(BaseModel):
    drive_ids: List[int]
    enabled_styles: List[str]


class FlowJobConfig(BaseModel):
    enabled: bool = True
    stop_on_error: bool = True


class SyncFlowJobConfig(BaseModel):
    """Sync Drives step. Poster and artwork drives are separate drive types. Artwork is
    opt-in, matching the Asset Renamer's Include selector (which defaults to posters)."""
    enabled: bool = True
    stop_on_error: bool = True
    posters: bool = True
    artwork: bool = False


class DetectFlowJobConfig(BaseModel):
    """Detect Unmatched step: one slot-aware pass over the Include selection, no per-asset toggle."""
    enabled: bool = True
    stop_on_error: bool = True


class CleanupFlowJobConfig(BaseModel):
    enabled: bool = True
    delete_unknown: bool = False


class IdarrFlowJobConfig(BaseModel):
    enabled: bool = False
    stop_on_error: bool = False
    scope_indices: List[int] = Field(default_factory=list)
    sync_after_run: bool = False


class FlowConfig(BaseModel):
    idarr: IdarrFlowJobConfig = Field(default_factory=IdarrFlowJobConfig)
    sync_drives: SyncFlowJobConfig = Field(default_factory=SyncFlowJobConfig)
    rename_assets: FlowJobConfig = FlowJobConfig(enabled=True, stop_on_error=True)
    detect_unmatched: DetectFlowJobConfig = Field(default_factory=DetectFlowJobConfig)
    border_replacer: FlowJobConfig = FlowJobConfig(enabled=False, stop_on_error=True)
    plex_upload: FlowJobConfig = FlowJobConfig(enabled=False, stop_on_error=False)
    cleanup_assets: CleanupFlowJobConfig = Field(default_factory=CleanupFlowJobConfig)


class FlowRunRequest(BaseModel):
    dry_run: bool = False
    workflow_id: Optional[int] = None


class WorkflowResponse(BaseModel):
    id: int
    name: str
    is_default: bool
    config: Dict[str, Any]


class WorkflowCreateRequest(BaseModel):
    name: str
    config: Optional[FlowConfig] = None


class WorkflowUpdateRequest(BaseModel):
    name: Optional[str] = None
    config: Optional[FlowConfig] = None
    is_default: Optional[bool] = None


@router.post("/rename")
def rename_posters(
    payload: RenameRequestPayload,
    db: Session = Depends(get_db)
) -> Dict[str, Any]:
    """
    Start Poster Renamer job in background.
    Returns immediately with job_id while rename executes asynchronously.
    """
    try:
        config = payload.config

        dest_dir = config.destination or config.destination_dir
        if not dest_dir:
            raise HTTPException(status_code=400, detail="Destination directory not specified")

        priority_setting = get_setting(db, SETTING_POSTER_DRIVE_PRIORITY)

        if not priority_setting:
            log_warning(LogTags.RENAMER, "No drive priority configured")
            raise HTTPException(
                status_code=400,
                detail="No drive priority configured. Please configure drive priority in Asset Manager → Drive Priority tab."
            )

        try:
            priority_data = json.loads(priority_setting.value)
            drive_ids = priority_data.get("drive_ids", [])

            if not drive_ids:
                log_warning(LogTags.RENAMER, "Drive priority list is empty")
                raise HTTPException(
                    status_code=400,
                    detail="Drive priority list is empty. Please add drives to the priority list in Asset Manager → Drive Priority tab."
                )

            drives_available = db.query(Drive).filter(
                Drive.id.in_(drive_ids),
                Drive.subscribed == True
            ).count()

            if drives_available == 0:
                log_warning(LogTags.RENAMER, "No drives in priority list are subscribed (endpoint validation)")
                raise HTTPException(
                    status_code=400,
                    detail="No drives in priority list are subscribed. Please subscribe to drives in the GDrives page and add them to Asset Manager → Drive Priority tab."
                )

        except json.JSONDecodeError:
            log_error(LogTags.RENAMER, "Failed to parse drive priority data (endpoint)")
            raise HTTPException(
                status_code=400,
                detail="Drive priority configuration is invalid. Please reconfigure in Asset Manager → Drive Priority tab."
            )

        job = create_job(
            db,
            job_type=JOB_TYPE_POSTER_RENAMER,
            message=format_start_message("poster renamer"),
        )
        job_id = job.id

        log_job_queued(LogTags.RENAMER, "Poster Renamer", job_id)

        config_data = config.model_dump()
        job_queue.submit(run_rename_background_job, job_id, job_id, config_data)

        return job_started_response(
            job_id,
            "Poster Renamer queued in background. Monitor progress via job status.",
        )

    except HTTPException:
        raise
    except Exception as e:
        log_error(LogTags.RENAMER, f"Failed to start Poster Renamer: {e}\n{traceback.format_exc()}")
        raise HTTPException(status_code=500, detail="Failed to start Poster Renamer")


@router.post("/border-replacer/run")
def run_border_replacer(
    payload: Optional[BorderReplacerRunRequest] = None,
    db: Session = Depends(get_db)
) -> Dict[str, Any]:
    """
    Start border replacer job in background.
    Returns immediately with job_id while border replacer executes asynchronously.
    """
    try:
        source_dir = get_poster_destination(db)
        _require_existing_path(source_dir, f"Destination directory does not exist: {source_dir}")

        dry_run = payload.dry_run if payload else False
        mode = payload.mode if payload else None

        if not mode:
            mode_setting = get_setting(db, SETTING_BORDER_REPLACER_MODE)
            mode = mode_setting.value if mode_setting else "incremental"

        if mode not in ["full", "incremental"]:
            mode = "incremental"

        mode_label = " (incremental)" if mode == "incremental" else " (full)"
        job = create_job(
            db,
            job_type=JOB_TYPE_BORDER_REPLACER,
            message=format_start_message("border replacer", dry_run=dry_run, qualifier=mode_label.strip()),
        )
        job_id = job.id

        log_job_queued(LogTags.RENAMER, "Border replacer", job_id, f", mode: {mode}")

        job_queue.submit(run_border_replacer_background_job, job_id, job_id, dry_run, mode)

        return job_started_response(
            job_id,
            "Border replacer queued in background. Monitor progress via job status.",
        )

    except HTTPException:
        raise
    except Exception as e:
        log_error(LogTags.RENAMER, f"Failed to start border replacer: {e}\n{traceback.format_exc()}")
        raise HTTPException(status_code=500, detail="Failed to start border replacer")


# --- Border overlay frames (bundled presets + user uploads) ---

OVERLAY_SIZE = (1000, 1500)
# Bundled default poster used for border previews, shipped in backend/assets/ as
# border_preview_poster.<ext>. Developer-provided; not user-uploadable.
ASSETS_DIR = BUNDLED_OVERLAY_DIR.parent


def _default_preview_poster_path() -> Optional[str]:
    """Locate the bundled default preview poster (border_preview_poster.<ext>) if present."""
    for ext in ("png", "jpg", "jpeg", "webp"):
        candidate = ASSETS_DIR / f"border_preview_poster.{ext}"
        if candidate.is_file():
            return str(candidate)
    return None


def _load_preview_base(db: Session) -> Image.Image:
    """Return a 1000x1500 RGB poster for previews: the bundled default preview poster if
    present, otherwise a CL2K-style drive poster, otherwise any drive poster, otherwise a
    neutral placeholder."""
    # 1. Bundled default preview poster (developer-provided) wins.
    default_path = _default_preview_poster_path()
    if default_path:
        try:
            with Image.open(default_path) as src:
                return src.convert("RGB").resize(OVERLAY_SIZE)
        except Exception:
            pass

    # 2. Prefer a CL2K-style drive poster.
    sample = (
        db.query(Poster)
        .join(Drive, Drive.drive_id == Poster.drive_id)
        .filter(Drive.style_type == "CL2K")
        .order_by(Poster.id)
        .first()
    )
    # 3. Fall back to any indexed drive poster.
    if not sample:
        sample = (
            db.query(Poster)
            .filter(Poster.drive_id != "border_processed")
            .order_by(Poster.id)
            .first()
        )

    sample_path = sample.file_path if sample and sample.file_path else None
    try:
        if sample_path and os.path.isfile(sample_path):
            with Image.open(sample_path) as src:
                return src.convert("RGB").resize(OVERLAY_SIZE)
    except Exception:
        pass

    return Image.new("RGB", OVERLAY_SIZE, (40, 40, 40))


@router.get("/border-replacer/overlays")
def list_border_overlays() -> Dict[str, Any]:
    """List available border-frame overlays from bundled presets and user uploads."""
    overlays: List[Dict[str, str]] = []
    seen: set[str] = set()
    # User dir first so user uploads shadow presets of the same name.
    for base, source in ((USER_OVERLAY_DIR, "user"), (BUNDLED_OVERLAY_DIR, "preset")):
        try:
            if not os.path.isdir(base):
                continue
            for fname in sorted(os.listdir(base)):
                if not fname.lower().endswith(".png") or fname in seen:
                    continue
                seen.add(fname)
                overlays.append({"name": fname, "source": source})
        except OSError:
            continue
    return {"overlays": overlays}


@router.get("/border-replacer/overlays/{name}/image")
def get_border_overlay_image(name: str) -> Response:
    """Serve a border-overlay PNG (for thumbnails/previews)."""
    path = resolve_overlay_path(name)
    if not path:
        raise HTTPException(status_code=404, detail="Overlay not found")
    with open(path, "rb") as f:
        return Response(content=f.read(), media_type="image/png")


def _validate_and_store_overlay(raw: bytes, filename: str) -> None:
    """Decode/validate a PNG overlay and write it to the user dir. Blocking — run
    off the event loop. Raises HTTPException on invalid input."""
    try:
        with Image.open(io.BytesIO(raw)) as img:
            img.load()
            size = img.size
            # Real transparency: an alpha band (RGBA/LA/PA) or a palette/grayscale
            # `transparency` entry. An opaque palette ("P") image has neither.
            has_alpha = "A" in img.getbands() or img.info.get("transparency") is not None
    except (UnidentifiedImageError, OSError):
        raise HTTPException(status_code=400, detail="File is not a valid PNG image")

    if size != OVERLAY_SIZE:
        raise HTTPException(status_code=400, detail=f"Overlay must be {OVERLAY_SIZE[0]}x{OVERLAY_SIZE[1]} (got {size[0]}x{size[1]})")
    if not has_alpha:
        raise HTTPException(status_code=400, detail="Overlay PNG must have transparency (a see-through center)")

    USER_OVERLAY_DIR.mkdir(parents=True, exist_ok=True)
    dest = USER_OVERLAY_DIR / filename
    with open(dest, "wb") as f:
        f.write(raw)


@router.post("/border-replacer/overlays/upload")
async def upload_border_overlay(file: UploadFile = File(...)) -> Dict[str, Any]:
    """Save a user border-frame overlay. Requires a 1000x1500 PNG with transparency."""
    filename = os.path.basename(file.filename or "")
    if not filename.lower().endswith(".png"):
        raise HTTPException(status_code=400, detail="Overlay must be a .png file")

    raw = await file.read()
    # Image decode + disk write are blocking; keep them off the single-worker loop.
    await run_in_threadpool(_validate_and_store_overlay, raw, filename)
    log_user_action(f"Uploaded border overlay: {filename}")
    return {"success": True, "name": filename, "source": "user"}


@router.delete("/border-replacer/overlays/{name}")
def delete_border_overlay(name: str) -> Dict[str, Any]:
    """Delete a user-uploaded overlay. Bundled presets are immutable."""
    safe = os.path.basename(name)
    user_path = USER_OVERLAY_DIR / safe
    if not user_path.is_file():
        if resolve_overlay_path(safe):
            raise HTTPException(status_code=403, detail="Preset overlays cannot be deleted")
        raise HTTPException(status_code=404, detail="Overlay not found")
    try:
        user_path.unlink()
    except OSError:
        raise HTTPException(status_code=500, detail="Failed to delete overlay")
    log_user_action(f"Deleted border overlay: {safe}")
    return {"success": True, "deleted": safe}


@router.get("/border-replacer/preview")
def border_replacer_preview(
    style: str = "solid",
    color: str = "#000000",
    border_width: int = 26,
    gradient_colors: str = "",
    gradient_direction: str = "vertical",
    overlay: str = "",
    inner_effect: str = "none",
    inner_color: str = "#000000",
    inner_opacity: int = 70,
    inner_width: int = 8,
    fade_width: int = 8,
    corner_radius: int = 0,
    remove_existing: bool = False,
    passthrough: bool = False,
    db: Session = Depends(get_db),
) -> Response:
    """Render a sample poster with the given border style/effect for live preview. With a
    corner_radius the PNG's outer corners are clipped by that radius too, so the preview shows
    the poster the way a client that rounds corners will."""
    base = _load_preview_base(db)

    if passthrough:
        # Nothing configured — show the original poster unchanged (matches the
        # runtime behavior where an empty config leaves posters untouched).
        buf = io.BytesIO()
        base.save(buf, format="PNG")
        return Response(
            content=buf.getvalue(),
            media_type="image/png",
            headers={"Cache-Control": "no-store"},
        )

    bw = max(1, min(int(border_width or 26), 200))

    style_opts = {
        "style": style,
        "gradient_colors": [c.strip() for c in gradient_colors.split(",") if c.strip()],
        "gradient_direction": gradient_direction,
        "overlay_path": resolve_overlay_path(overlay) if overlay else None,
        "remove_existing": remove_existing,
        "inner_effect": inner_effect,
        "inner_color": inner_color,
        "inner_opacity": inner_opacity,
        "inner_width": inner_width,
        "fade_width": fade_width,
        "corner_radius": corner_radius,
    }

    rendered = _render_bordered_image(base, bw, _hex_to_rgb(color), style_opts)
    cr = max(0, min(int(corner_radius or 0), 500))
    if cr > 0:
        w, h = rendered.size
        rendered = rendered.convert("RGBA")
        rendered.putalpha(_rounded_box_mask(rendered.size, (0, 0, w - 1, h - 1), cr))
    buf = io.BytesIO()
    rendered.save(buf, format="PNG")
    return Response(
        content=buf.getvalue(),
        media_type="image/png",
        headers={"Cache-Control": "no-store"},
    )


@router.get("/config")
def get_rename_config(db: Session = Depends(get_db)) -> Dict[str, Any]:
    """
    Get Poster Renamer configuration.
    """
    try:
        config: Dict[str, Any] = {}

        dest_dir_setting = get_setting(db, SETTING_POSTER_DESTINATION)
        config["destination"] = dest_dir_setting.value if dest_dir_setting else ""
        # The effective blank-destination fallback — the UI shows this instead of assuming /config
        config["default_destination"] = DEFAULT_POSTER_DESTINATION
        # Lets the UI phrase path help for the install type (volume mounts vs plain folders)
        config["is_docker"] = running_in_container()

        action_type_setting = get_setting(db, SETTING_POSTER_ACTION_TYPE)
        config["action_type"] = action_type_setting.value if action_type_setting else "copy"

        asset_folders_setting = get_setting(db, SETTING_POSTER_ASSET_FOLDERS)
        config["asset_folders"] = asset_folders_setting.value.lower() == "true" if asset_folders_setting else True

        config["dry_run"] = False
        config["match_threshold"] = 0.8

        return config

    except Exception as e:
        log_error(LogTags.RENAMER, f"Error getting Poster Renamer config: {e}\n{traceback.format_exc()}")
        raise HTTPException(status_code=500, detail="Error getting Poster Renamer config")


@router.post("/config")
def save_rename_config(
    config: PosterConfig,
    db: Session = Depends(get_db)
) -> Dict[str, bool]:
    """
    Save Poster Renamer configuration.
    """
    try:
        # An explicit blank means "use the default" — store it rather than dropping the
        # write, which would silently keep the old path. Omitting both fields (None)
        # still leaves the setting alone. destination_dir is the legacy alias.
        dest = config.destination if config.destination is not None else config.destination_dir
        if dest is not None:
            upsert_setting(db, SETTING_POSTER_DESTINATION, dest.strip() or DEFAULT_POSTER_DESTINATION)

        if config.action_type is not None:
            upsert_setting(db, SETTING_POSTER_ACTION_TYPE, config.action_type)

        if config.asset_folders is not None:
            upsert_setting(db, SETTING_POSTER_ASSET_FOLDERS, "true" if config.asset_folders else "false")

        db.commit()
        return {"success": True}

    except Exception as e:
        db.rollback()
        log_error(LogTags.RENAMER, f"Error saving Poster Renamer config: {e}\n{traceback.format_exc()}")
        raise HTTPException(status_code=500, detail="Error saving Poster Renamer config")


@router.get("/stats")
def get_poster_stats(db: Session = Depends(get_db)) -> Dict[str, Any]:
    """
    Get poster statistics from last rename operation, or scan organized folder if no stats stored.
    """
    try:
        subscribed_drives = db.query(Drive).filter(Drive.subscribed == True).all()

        total_posters = 0
        for drive in subscribed_drives:
            count = db.query(Poster).filter(Poster.drive_id == drive.drive_id).count()
            total_posters += count

        last_scan = None
        for drive in subscribed_drives:
            if drive.last_synced and (not last_scan or drive.last_synced > last_scan):
                last_scan = drive.last_synced

        stats_setting = get_setting(db, SETTING_POSTER_RENAMER_STATS)

        matched_posters = 0
        collections = 0
        movies = 0
        series = 0
        style_counts: Dict[str, Any] = {}
        drive_usage: List[Dict[str, Any]] = []
        artwork_drive_usage: List[Dict[str, Any]] = []

        if stats_setting and stats_setting.value:
            try:
                stored_stats = json.loads(stats_setting.value)
                matched_posters = stored_stats.get("total_matched", 0)
                collections = stored_stats.get("collections", 0)
                movies = stored_stats.get("movies", 0)
                series = stored_stats.get("series", 0)
                style_counts = stored_stats.get("style_counts", {})
                drive_usage = stored_stats.get("drive_usage", [])
                artwork_drive_usage = stored_stats.get("artwork_drive_usage", [])
            except json.JSONDecodeError:
                pass
        else:
            dest_setting = get_setting(db, SETTING_POSTER_DESTINATION)

            if dest_setting and dest_setting.value:
                dest_dir = Path(dest_setting.value)

                if dest_dir.exists():
                    for item in dest_dir.rglob("*"):
                        if item.is_file() and item.suffix.lower() in POSTER_EXTENSIONS:
                            matched_posters += 1

                            path_str = str(item.relative_to(dest_dir)).lower()
                            filename = item.stem.lower()

                            if 'collection' in path_str or 'collection' in filename:
                                collections += 1
                            elif 'season' in path_str or 'season' in filename:
                                series += 1
                            else:
                                parent_has_seasons = False
                                if item.parent != dest_dir:
                                    for sibling in item.parent.iterdir():
                                        if sibling.is_dir() and 'season' in sibling.name.lower():
                                            parent_has_seasons = True
                                            break

                                if parent_has_seasons:
                                    series += 1
                                else:
                                    movies += 1

        unmatched_posters = max(0, total_posters - matched_posters)

        return {
            "total_posters": total_posters,
            "matched_posters": matched_posters,
            "unmatched_posters": unmatched_posters,
            "collections": collections,
            "movies": movies,
            "series": series,
            "last_scan": last_scan.isoformat() if last_scan else None,
            "style_counts": style_counts,
            "drive_usage": drive_usage,
            "artwork_drive_usage": artwork_drive_usage,
        }

    except Exception as e:
        log_error(LogTags.RENAMER, f"Error getting poster stats: {e}\n{traceback.format_exc()}")
        raise HTTPException(status_code=500, detail="Error getting poster stats")


# Per-item lists from the last rename; megabytes on a big library, so only the views that show them fetch these
STATS_ITEM_LISTS = ("style_fallbacks", "drive_outranked", "artwork_drive_items", "artwork_drive_outranked")


@router.get("/stats/items")
def get_poster_stats_items(db: Session = Depends(get_db)) -> Dict[str, Any]:
    """Fallback, drive-item and outranked lists from the last rename, kept off /stats"""
    stats_setting = get_setting(db, SETTING_POSTER_RENAMER_STATS)
    stored: Dict[str, Any] = {}
    if stats_setting and stats_setting.value:
        try:
            stored = json.loads(stats_setting.value)
        except json.JSONDecodeError:
            stored = {}
    if not isinstance(stored, dict):
        stored = {}
    return {key: stored.get(key) or {} for key in STATS_ITEM_LISTS}


@router.get("/drive-image")
def get_drive_image(path: str, db: Session = Depends(get_db)) -> FileResponse:
    """Serve a poster/artwork source file for the drive-usage previews. Containment under a
    known drive folder is the security boundary — the route is auth-exempt so <img src> works."""
    from models.artwork_drive import ArtworkDrive

    try:
        target = Path(path).resolve()
    except (OSError, ValueError):
        raise HTTPException(status_code=400, detail="Invalid path")
    if not target.is_file():
        raise HTTPException(status_code=404, detail="File not found")

    for model in (Drive, ArtworkDrive):
        for drive in db.query(model).all():
            root = Path(drive.get_local_path(validate=False)).resolve()
            try:
                target.relative_to(root)
            except ValueError:
                continue
            return FileResponse(target, headers={"Cache-Control": "private, max-age=600"})

    raise HTTPException(status_code=403, detail="Path outside drive folders")


class PosterOverrideInput(BaseModel):
    media_type: str
    tmdb_id: Optional[int] = None
    tvdb_id: Optional[int] = None
    imdb_id: Optional[str] = None
    title: str
    year: Optional[int] = None
    domain: str = "poster"  # poster | artwork
    scope: str = "slot"  # slot (one poster/season/artwork slot) | set (all of them)
    season: Optional[int] = None  # poster domain only
    slot: Optional[str] = None  # artwork domain only: logo | background | square, or an episode card's 'S01E01'
    drive_id: str
    file: Optional[str] = None  # slot scope only: absolute path of one file on that drive


def _override_drive_roots(db: Session) -> Dict[str, Dict[str, Path]]:
    """Local roots per domain: poster drives and artwork drives are separate tables."""
    from models.artwork_drive import ArtworkDrive

    return {
        "poster": {d.drive_id: Path(d.get_local_path(validate=False)) for d in db.query(Drive).all()},
        "artwork": {d.drive_id: Path(d.get_local_path(validate=False)) for d in db.query(ArtworkDrive).all()},
    }


def _override_file_path(ov, roots: Dict[str, Dict[str, Path]]) -> Optional[str]:
    """Absolute path of a file-level override, or None (stored relative to the drive root)."""
    domain = getattr(ov, "domain", None) or "poster"
    root = roots.get(domain, {}).get(ov.drive_id) if ov.file else None
    return str(root / ov.file) if root else None


def _override_dict(ov, roots: Optional[Dict[str, Dict[str, Path]]] = None) -> Dict[str, Any]:
    return {
        "id": ov.id,
        "media_type": ov.media_type,
        "tmdb_id": ov.tmdb_id,
        "tvdb_id": ov.tvdb_id,
        "imdb_id": ov.imdb_id,
        "title": ov.title,
        "year": ov.year,
        "domain": getattr(ov, "domain", None) or "poster",
        "scope": ov.scope,
        "season": ov.season,
        "slot": ov.slot,
        "drive_id": ov.drive_id,
        "file": _override_file_path(ov, roots or {}),
    }


@router.get("/overrides")
def list_poster_overrides(db: Session = Depends(get_db)) -> List[Dict[str, Any]]:
    from models.poster_override import PosterOverride
    roots = _override_drive_roots(db)
    return [_override_dict(ov, roots) for ov in db.query(PosterOverride).order_by(PosterOverride.id).all()]


@router.post("/overrides")
def upsert_poster_override(payload: PosterOverrideInput, db: Session = Depends(get_db)) -> Dict[str, Any]:
    """Create an override, or repoint the existing one for the same target (item + scope +
    season) at a different drive, or at one specific file on a drive."""
    from models.poster_override import PosterOverride

    roots = _override_drive_roots(db)
    if payload.scope not in ("slot", "set"):
        raise HTTPException(status_code=400, detail="scope must be 'slot' or 'set'")
    if payload.media_type not in ("movie", "show", "collection"):
        raise HTTPException(status_code=400, detail="media_type must be movie, show or collection")
    if payload.domain not in ("poster", "artwork"):
        raise HTTPException(status_code=400, detail="domain must be 'poster' or 'artwork'")
    if payload.domain == "artwork":
        is_card = bool(payload.slot and re.fullmatch(r"S\d+E\d+", payload.slot))
        if payload.scope == "slot" and not is_card and payload.slot not in ("logo", "background", "square"):
            raise HTTPException(status_code=400, detail="slot must be logo, background, square or an episode like S01E01")
        if is_card and (payload.media_type != "show" or payload.scope != "slot" or not payload.file):
            raise HTTPException(status_code=400, detail="an episode card is pinned as one file to one episode of a show")
        if payload.drive_id not in roots["artwork"]:
            raise HTTPException(status_code=404, detail="Unknown artwork drive")
    elif payload.drive_id not in roots["poster"]:
        raise HTTPException(status_code=404, detail="Unknown drive")

    rel_file: Optional[str] = None
    if payload.file:
        if payload.scope != "slot":
            raise HTTPException(status_code=400, detail="file picks apply to one slot (poster, season or artwork piece)")
        root = roots[payload.domain][payload.drive_id].resolve()
        try:
            target = Path(payload.file).resolve()
            rel_file = str(target.relative_to(root))
        except (OSError, ValueError):
            raise HTTPException(status_code=400, detail="File is not inside that drive's folder")
        if not target.is_file():
            raise HTTPException(status_code=404, detail="File not found on that drive")

    def _same_item(ov) -> bool:
        if payload.tmdb_id and ov.tmdb_id:
            return ov.tmdb_id == payload.tmdb_id
        return (ov.title or "").strip().lower() == payload.title.strip().lower() and ov.year == payload.year

    season = payload.season if payload.domain == "poster" and payload.scope == "slot" else None
    slot = payload.slot if payload.domain == "artwork" and payload.scope == "slot" else None
    existing = next(
        (ov for ov in db.query(PosterOverride).filter(PosterOverride.media_type == payload.media_type).all()
         if (getattr(ov, "domain", None) or "poster") == payload.domain
         and ov.scope == payload.scope and ov.season == season and ov.slot == slot and _same_item(ov)),
        None,
    )
    if existing:
        existing.drive_id = payload.drive_id
        existing.file = rel_file
        ov = existing
    else:
        ov = PosterOverride(
            media_type=payload.media_type,
            tmdb_id=payload.tmdb_id,
            tvdb_id=payload.tvdb_id,
            imdb_id=payload.imdb_id,
            title=payload.title,
            year=payload.year,
            domain=payload.domain,
            scope=payload.scope,
            season=season,
            slot=slot,
            drive_id=payload.drive_id,
            file=rel_file,
        )
        db.add(ov)
    db.commit()
    db.refresh(ov)
    return _override_dict(ov, roots)


@router.delete("/overrides/{override_id}")
def delete_poster_override(override_id: int, db: Session = Depends(get_db)) -> Dict[str, Any]:
    from models.poster_override import PosterOverride

    ov = db.query(PosterOverride).filter(PosterOverride.id == override_id).first()
    if not ov:
        raise HTTPException(status_code=404, detail="Override not found")
    db.delete(ov)
    db.commit()
    return {"success": True}


@router.get("/library-search")
def search_library_items(q: str = "", limit: int = 50, refresh: bool = False, db: Session = Depends(get_db)) -> Dict[str, Any]:
    """Title search over the library the poster renamer places for, for the "Use for…" poster
    pick. Blocking on purpose: the first hit fetches the media sources, later ones hit a cache."""
    from services.library_search import search_library

    try:
        return search_library(db, q, limit=max(1, min(limit, 200)), refresh=refresh)
    except Exception as e:
        log_error(LogTags.API, f"Library search failed: {e}\n{traceback.format_exc()}")
        raise HTTPException(status_code=500, detail="Library search failed")


@router.get("/priority")
def get_drive_priority(db: Session = Depends(get_db)) -> Dict[str, Any]:
    """
    Get drive priority configuration.
    """
    try:
        priority_setting = get_setting(db, SETTING_POSTER_DRIVE_PRIORITY)

        if priority_setting:
            priority_data = json.loads(priority_setting.value)
            return {
                "drive_ids": priority_data.get("drive_ids", []),
                "enabled_styles": priority_data.get("enabled_styles", ["MM2K", "CL2K", "Custom"])
            }

        return {
            "drive_ids": [],
            "enabled_styles": ["MM2K", "CL2K", "Custom"]
        }

    except Exception as e:
        log_error(LogTags.RENAMER, f"Error getting drive priority: {e}\n{traceback.format_exc()}")
        raise HTTPException(status_code=500, detail="Error getting drive priority")


@router.post("/priority")
def save_drive_priority(
    priority: DrivePriority,
    db: Session = Depends(get_db)
) -> Dict[str, bool]:
    """
    Save drive priority configuration.
    """
    try:
        priority_data = {
            "drive_ids": priority.drive_ids,
            "enabled_styles": priority.enabled_styles
        }

        from api.drives import _PRIORITY_LOCK, _save_removed_priority_map
        with _PRIORITY_LOCK:
            upsert_setting(db, SETTING_POSTER_DRIVE_PRIORITY, json.dumps(priority_data))
            # A manual reorder defines a fresh order — stale stashed positions no longer apply
            _save_removed_priority_map(db, {})
            db.commit()

        log_user_action(
            f"Updated drive priority: {len(priority.drive_ids)} drives, {len(priority.enabled_styles)} styles enabled",
            drives=len(priority.drive_ids),
            styles=len(priority.enabled_styles)
        )

        return {"success": True}

    except Exception as e:
        db.rollback()
        log_error(LogTags.RENAMER, f"Error saving drive priority: {e}\n{traceback.format_exc()}")
        raise HTTPException(status_code=500, detail="Error saving drive priority")


@router.get("/auto-run-border")
def get_auto_run_border(db: Session = Depends(get_db)) -> Dict[str, bool]:
    """
    Get auto-run border replacer setting.
    """
    try:
        setting = get_setting(db, SETTING_AUTO_RUN_BORDER)
        return {"enabled": setting.value.lower() == "true" if setting else False}
    except Exception as e:
        log_error(LogTags.RENAMER, f"Error getting auto-run border setting: {e}\n{traceback.format_exc()}")
        raise HTTPException(status_code=500, detail="Error getting auto-run border setting")


@router.post("/auto-run-border")
def save_auto_run_border(
    enabled: bool,
    db: Session = Depends(get_db)
) -> Dict[str, bool]:
    """
    Save auto-run border replacer setting.
    """
    try:
        upsert_setting(db, SETTING_AUTO_RUN_BORDER, "true" if enabled else "false")

        db.commit()

        log_user_action(
            f"Auto-run border replacer {'enabled' if enabled else 'disabled'}",
            setting_key=SETTING_AUTO_RUN_BORDER,
            value=enabled
        )

        return {"success": True}
    except Exception as e:
        db.rollback()
        log_error(LogTags.RENAMER, f"Error saving auto-run border setting: {e}\n{traceback.format_exc()}")
        raise HTTPException(status_code=500, detail="Error saving auto-run border setting")


@router.get("/auto-run-cleanup")
def get_auto_run_cleanup(db: Session = Depends(get_db)) -> Dict[str, bool]:
    """Get the asset-cleanup toggle (and its delete-unknown sub-toggle)."""
    try:
        enabled_setting = get_setting(db, SETTING_AUTO_RUN_CLEANUP)
        delete_unknown_setting = get_setting(db, SETTING_CLEANUP_DELETE_UNKNOWN)
        return {
            "enabled": enabled_setting.value.lower() == "true" if enabled_setting else True,
            "delete_unknown": delete_unknown_setting.value.lower() == "true" if delete_unknown_setting else False,
        }
    except Exception as e:
        log_error(LogTags.CLEANUP, f"Error getting auto-run cleanup setting: {e}\n{traceback.format_exc()}")
        raise HTTPException(status_code=500, detail="Error getting auto-run cleanup setting")


@router.post("/auto-run-cleanup")
def save_auto_run_cleanup(
    enabled: bool,
    delete_unknown: bool = False,
    db: Session = Depends(get_db)
) -> Dict[str, bool]:
    """Save the asset-cleanup toggle (and its delete-unknown sub-toggle)."""
    try:
        upsert_setting(db, SETTING_AUTO_RUN_CLEANUP, "true" if enabled else "false")
        upsert_setting(db, SETTING_CLEANUP_DELETE_UNKNOWN, "true" if delete_unknown else "false")
        db.commit()
        log_user_action(
            f"Auto-run asset cleanup {'enabled' if enabled else 'disabled'}"
            f"{' (delete unknown)' if delete_unknown else ''}",
            setting_key=SETTING_AUTO_RUN_CLEANUP,
            value=enabled,
            delete_unknown=delete_unknown,
        )
        return {"success": True}
    except Exception as e:
        db.rollback()
        log_error(LogTags.CLEANUP, f"Error saving auto-run cleanup setting: {e}\n{traceback.format_exc()}")
        raise HTTPException(status_code=500, detail="Error saving auto-run cleanup setting")


@router.get("/scan")
def scan_poster_directory(source_path: Optional[str] = None, db: Session = Depends(get_db)) -> Dict[str, Any]:
    """
    Scan poster directory (placeholder for future implementation).
    """
    return {"scanned": 0, "found": []}


@router.get("/unmatched-stats")
def get_unmatched_stats(db: Session = Depends(get_db)) -> Dict[str, Any]:
    """
    Get cached unmatched media statistics (per-item ignore list applied).
    """
    try:
        unmatched_service = UnmatchedAssetsService(db)
        return unmatched_service.filter_ignored_results(unmatched_service.get_cached_results())
    except Exception as e:
        log_error(LogTags.UNMATCHED, f"Error getting stats: {e}\n{traceback.format_exc()}")
        raise HTTPException(status_code=500, detail="Error getting unmatched stats")


class UnmatchedIgnoreItem(BaseModel):
    """One entry on the unmatched ignore list, identified by ids (preferred) or title+year."""
    media_type: str = Field(pattern="^(movie|show|series|collection)$")
    title: str
    year: Optional[int] = None
    tmdb_id: Optional[int] = None
    tvdb_id: Optional[int] = None
    imdb_id: Optional[str] = None


@router.get("/unmatched-ignore-items")
def get_unmatched_ignore_items(db: Session = Depends(get_db)) -> Dict[str, Any]:
    """List items the user hid from unmatched detection."""
    return {"items": UnmatchedAssetsService(db).get_ignore_items()}


@router.post("/unmatched-ignore-items")
def add_unmatched_ignore_item(item: UnmatchedIgnoreItem, db: Session = Depends(get_db)) -> Dict[str, Any]:
    """Add an item to the unmatched ignore list; it disappears from unmatched stats immediately."""
    try:
        items = UnmatchedAssetsService(db).add_ignore_item(item.model_dump())
        log_user_action(f"Added '{item.title}' to unmatched ignore list")
        return {"items": items}
    except Exception as e:
        log_error(LogTags.UNMATCHED, f"Error adding ignore item: {e}\n{traceback.format_exc()}")
        raise HTTPException(status_code=500, detail="Error adding item to ignore list")


@router.post("/unmatched-ignore-items/remove")
def remove_unmatched_ignore_item(item: UnmatchedIgnoreItem, db: Session = Depends(get_db)) -> Dict[str, Any]:
    """Remove an item from the unmatched ignore list; it shows as unmatched again."""
    try:
        items = UnmatchedAssetsService(db).remove_ignore_item(item.model_dump())
        log_user_action(f"Removed '{item.title}' from unmatched ignore list")
        return {"items": items}
    except Exception as e:
        log_error(LogTags.UNMATCHED, f"Error removing ignore item: {e}\n{traceback.format_exc()}")
        raise HTTPException(status_code=500, detail="Error removing item from ignore list")


class MatchReportRequest(BaseModel):
    """One unmatched row, as shown in the modal, to diagnose."""
    media_type: str = Field(pattern="^(movies|series|collections)$")
    title: str
    year: Optional[int] = None
    tmdb_id: Optional[int] = None
    tvdb_id: Optional[int] = None
    imdb_id: Optional[str] = None
    missing_seasons: Optional[List[int]] = None
    # True for series rows listed under "missing main poster".
    missing_main: bool = False
    # None = poster report; set for artwork unmatched rows.
    artwork_type: Optional[str] = Field(default=None, pattern="^(logo|background|squareart)$")


@router.post("/unmatched-match-report")
def unmatched_match_report(payload: MatchReportRequest, db: Session = Depends(get_db)) -> Dict[str, Any]:
    """Queue the single-item "why isn't this matching" report as a background job. The build
    pulls the library, probes TMDB/TVDB/media servers and rescans every priority drive, which
    takes minutes on a large library — past any reverse proxy's timeout — so the request
    returns a job id and the modal polls the job for progress and the finished report."""
    try:
        item = payload.model_dump()
        label = match_report_label(item)
        job = create_job(
            db,
            job_type=JOB_TYPE_MATCH_REPORT,
            message=f"Match report queued for {label}",
        )
        job_id = job.id
        log_job_queued(LogTags.UNMATCHED, "Match report", job_id, f": {label}")
        job_queue.submit(run_match_report_background_job, job_id, job_id, item)
        return job_started_response(job_id, "Match report queued in background.")
    except Exception as e:
        log_error(LogTags.UNMATCHED, f"Error starting match report: {e}\n{traceback.format_exc()}")
        raise HTTPException(status_code=500, detail="Error starting match report")


@router.get("/unmatched-match-report/{job_id}")
def unmatched_match_report_status(job_id: int, db: Session = Depends(get_db)) -> Dict[str, Any]:
    """Job status plus, once completed, the report payload. A completed job whose payload has
    already expired from the in-memory store reports status "expired"."""
    job = db.query(Job).filter(Job.id == job_id, Job.job_type == JOB_TYPE_MATCH_REPORT).first()
    if not job:
        raise HTTPException(status_code=404, detail="Match report job not found")
    result = get_stored_match_report(job_id) if job.status == JOB_STATUS_COMPLETED else None
    status = "expired" if job.status == JOB_STATUS_COMPLETED and result is None else job.status
    return {
        "job_id": job.id,
        "status": status,
        "progress": job.progress,
        "message": job.message,
        "error": job.error,
        "result": result,
    }


@router.post("/detect-unmatched")
def start_unmatched_detection(
    db: Session = Depends(get_db)
) -> Dict[str, Any]:
    """
    Start unmatched media detection in background.
    Returns immediately with job_id while detection executes asynchronously.
    Finds media without matching posters in organized folder.
    """
    try:
        destination_dir = get_poster_destination(db)

        _require_existing_path(
            destination_dir,
            f"Destination directory does not exist: {destination_dir}. Run 'Rename Posters' first to create organized posters.",
        )

        job = create_job(
            db,
            job_type=JOB_TYPE_UNMATCHED_DETECTION,
            message=format_start_message("unmatched detection"),
        )
        job_id = job.id

        log_job_queued(LogTags.UNMATCHED, "Detection", job_id)

        # One slot-aware pass: a single Detect refreshes posters AND artwork (renamer parity).
        job_queue.submit(run_unmatched_detection_background_job, job_id, job_id)

        return job_started_response(
            job_id,
            "Unmatched detection queued in background. Monitor progress via job status.",
        )

    except HTTPException:
        raise
    except Exception as e:
        log_error(LogTags.UNMATCHED, f"Error during detection: {e}\n{traceback.format_exc()}")
        raise HTTPException(status_code=500, detail="Error starting unmatched detection")


class UnmatchedTmdbSearchRequest(BaseModel):
    title: str
    year: Optional[int] = None
    type: str  # "movie", "show", "collection"
    # Authoritative refs carried from Plex/*arr; when present we resolve the exact
    # TMDB entity by id instead of by title (language-independent — fixes foreign
    # titles where TVDB's English name doesn't exist on TMDB).
    tmdb_id: Optional[int] = None
    tvdb_id: Optional[int] = None
    imdb_id: Optional[str] = None
    # Shows TMDB doesn't know: fall through to TheTVDB (when configured). Opt-in — the
    # request modals send it; other callers still expect TMDB-backed candidates only.
    tvdb_fallback: bool = False


# Match reasons that mean TMDB really knows the title; anything looser leaves room for TVDB.
_CONFIDENT_REASONS = {"exact", "exact_title", "fuzzy_title_year", "fuzzy_title"}
_REASON_RANK = {
    "exact": 0, "exact_title": 1, "fuzzy_title_year": 2, "fuzzy_title": 3,
    "token_overlap_year": 4, "year_match_only": 5, "rank_fallback": 6,
}


def _rank_candidates(rows: list[Dict[str, Any]]) -> list[Dict[str, Any]]:
    """Id-resolved rows first, then by match reason; stable, so TMDB rows stay ahead of TVDB on ties."""
    return sorted(rows, key=lambda c: (0 if c.get("auto_matched") else 1, _REASON_RANK.get(str(c.get("match_reason")), 9)))


def _tvdb_show_candidates(db: Session, title: str, year: Optional[int], tvdb_id: Optional[int], *,
                          search: bool) -> list[Dict[str, Any]]:
    """Show candidates from TheTVDB: a carried tvdb_id resolves the exact series (auto-matched);
    ``search`` adds a title search scored like the TMDB rows. Empty when TVDB isn't configured or fails."""
    from services import tvdb

    api_key, pin = tvdb.get_tvdb_credentials(db)
    if not api_key:
        return []

    def candidate(row: Dict[str, Any], *, exact: bool) -> Optional[Dict[str, Any]]:
        try:
            sid = int(row.get("tvdb_id") or row.get("id") or 0)
        except (TypeError, ValueError):
            return None
        name = str(row.get("name") or "").strip()
        if not sid or not name:
            return None
        year_text = str(row.get("year") or row.get("firstAired") or row.get("first_air_time") or "").strip()
        imdb = None
        for rid in row.get("remote_ids") or row.get("remoteIds") or []:
            if isinstance(rid, dict) and str(rid.get("sourceName") or "").upper() == "IMDB":
                imdb = str(rid.get("id") or "").strip() or None
                break
        image = tvdb.absolute_image_url(row.get("image_url") or row.get("image"))
        return {
            "tmdb_id": None,
            "tvdb_id": sid,
            "imdb_id": imdb,
            "title": name,
            "year": int(year_text[:4]) if len(year_text) >= 4 and year_text[:4].isdigit() else None,
            "poster_url": image or None,
            "overview": str(row.get("overview") or "").strip(),
            "popularity": 0.0,
            "media_type": "show",
            "match_reason": "tvdb_id_exact" if exact else "tvdb_search",
            "auto_matched": exact,
            "source": "tvdb",
        }

    try:
        if tvdb_id:
            record = tvdb.fetch_series(tvdb_id=tvdb_id, api_key=api_key, pin=pin)
            hit = candidate(record, exact=True) if record else None
            if hit:
                log_info(LogTags.UNMATCHED, f"TVDB resolved '{title}' by id {tvdb_id} (TMDB has no entry for it)")
                return [hit]
        if not search:
            return []
        rows = tvdb.search_series(title=title, year=year, api_key=api_key, pin=pin)
        found = [c for c in (candidate(r, exact=False) for r in rows[:10]) if c]
        # Score with the TMDB matcher so the merge can rank both sources together.
        shaped = [{**c, "name": c["title"], "first_air_date": f"{c['year']}-01-01" if c["year"] else ""} for c in found]
        found = []
        for entry in _tmdb_score_candidates(title, year, shaped):
            row = entry["candidate"]
            row.pop("name", None)
            row.pop("first_air_date", None)
            row["match_reason"] = entry["reason"]
            found.append(row)
        log_info(LogTags.UNMATCHED, f"TVDB search for '{title}' (no confident TMDB match): {len(found)} candidates", year=year)
        return found
    except tvdb.TvdbError as exc:
        log_warning(LogTags.UNMATCHED, f"TVDB fallback for '{title}' failed: {exc}")
        return []


def _get_unmatched_tmdb_key(db: Session) -> str:
    """Get global TMDB API key."""
    setting = get_setting(db, SETTING_TMDB_API_KEY)
    if not setting or not setting.value:
        return ""
    return setting.value.strip()


_TMDB_TITLE_ALIASES: Dict[str, str] = {
    "&": "and", "and": "and",
    "vs.": "versus", "vs": "versus",
    "ep.": "episode", "ep": "episode",
    "vol.": "volume", "vol": "volume",
    "pt.": "part", "pt": "part",
    "dr.": "doctor", "dr": "doctor", "doctor": "doctor",
}


def _tmdb_normalize(value: str) -> str:
    """Normalize a title for comparison: strip accents, punctuation, apply canonical aliases."""
    normalized = re.sub(r"[''`\u02b9\u02bc]", "", str(value or ""))
    normalized = normalized.replace(":", "").replace("/", "")
    normalized = unicodedata.normalize("NFKD", normalized).encode("ASCII", "ignore").decode()
    words = re.split(r"(\W+)", normalized)
    mapped = [_TMDB_TITLE_ALIASES.get(t.lower(), t.lower()) if t.strip() else t for t in words]
    return re.sub(r"\s+", " ", "".join(mapped)).strip().lower()


def _tmdb_word_jaccard(left: str, right: str) -> float:
    left_words = set(re.findall(r"\w+", left.lower()))
    right_words = set(re.findall(r"\w+", right.lower()))
    if not left_words or not right_words:
        return 0.0
    return len(left_words & right_words) / len(left_words | right_words)


def _tmdb_score_candidates(
    title: str,
    year: Optional[int],
    candidates: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Score and sort TMDB candidate results using fuzzy title + year matching."""
    requested_norm = _tmdb_normalize(title)
    scored = []

    for candidate in candidates:
        if not isinstance(candidate, dict):
            continue

        candidate_title = str(candidate.get("title") or candidate.get("name") or "").strip()
        candidate_norms = [
            _tmdb_normalize(candidate_title),
            _tmdb_normalize(str(candidate.get("original_title") or "")),
            _tmdb_normalize(str(candidate.get("original_name") or "")),
        ]
        candidate_norms = [v for v in candidate_norms if v]
        if not candidate_norms:
            continue

        release_text = str(candidate.get("release_date") or candidate.get("first_air_date") or "").strip()
        candidate_year = int(release_text[:4]) if len(release_text) >= 4 and release_text[:4].isdigit() else None

        ratio = max(
            (SequenceMatcher(None, requested_norm, n).ratio() for n in candidate_norms),
            default=0.0,
        ) if requested_norm else 0.0
        jaccard = max(
            (_tmdb_word_jaccard(requested_norm, n) for n in candidate_norms),
            default=0.0,
        ) if requested_norm else 0.0

        exact_title = bool(requested_norm and any(requested_norm == n for n in candidate_norms))
        year_match = bool(isinstance(year, int) and isinstance(candidate_year, int) and year == candidate_year)
        year_close = bool(isinstance(year, int) and isinstance(candidate_year, int) and abs(year - candidate_year) <= 1)

        score = int(ratio * 60) + int(jaccard * 20)
        if exact_title:
            score += 15
        if year_match:
            score += 20
        elif year_close:
            score += 10

        if exact_title and year_match:
            reason = "exact"
        elif exact_title:
            reason = "exact_title"
        elif ratio >= 0.90 and (year_match or year_close):
            reason = "fuzzy_title_year"
        elif ratio >= 0.90:
            reason = "fuzzy_title"
        elif jaccard >= 0.75 and (year_match or year_close):
            reason = "token_overlap_year"
        elif year_match:
            reason = "year_match_only"
        else:
            reason = "rank_fallback"

        scored.append({"candidate": candidate, "score": score, "reason": reason})

    scored.sort(key=lambda x: x["score"], reverse=True)
    return scored


@router.post("/unmatched-tmdb-search")
def search_unmatched_tmdb(payload: UnmatchedTmdbSearchRequest, db: Session = Depends(get_db)) -> Dict[str, Any]:
    """
    Search TMDB for candidates matching an unmatched media item.
    Returns up to 10 candidate results with title, year, poster URL, and TMDB link.
    """
    title = (payload.title or "").strip()
    year = payload.year if isinstance(payload.year, int) else None
    media_type = (payload.type or "").strip().lower()

    if not title:
        raise HTTPException(status_code=400, detail="title is required")
    if media_type not in {"movie", "show", "collection", "person"}:
        raise HTTPException(status_code=400, detail="type must be one of: movie, show, collection, person")

    # Strip trailing (YYYY) from title if year is already provided separately,
    # so shows like "INVINCIBLE (2021)" don't get searched as "INVINCIBLE (2021)" + year=2021.
    import re as _re
    if year:
        title = _re.sub(r'\s*\(\d{4}\)\s*$', '', title).strip()

    # Strip trailing parenthetical language/region tags added by media managers
    # (e.g. "(NL)", "(UK)", "(US)", "(DE)") — only at end-of-string to avoid
    # stripping legitimate mid-title parentheticals like Roman numerals "(IV)".
    title = _re.sub(r'\s*\([A-Z]{2,3}\)\s*$', '', title).strip()

    tmdb_api_key = _get_unmatched_tmdb_key(db)
    if not tmdb_api_key:
        log_warning(LogTags.UNMATCHED, "Unmatched TMDB search blocked: TMDB API key is not configured")
        raise HTTPException(status_code=400, detail="TMDB API key is not configured. Add it in Settings → General → API Keys.")

    if media_type == "show":
        endpoint = "/search/tv"
        query_params: Dict[str, Any] = {"query": title, "include_adult": "false"}
        if year:
            query_params["first_air_date_year"] = year
        tmdb_entity = "tv"
        response_media_type = "show"
    elif media_type == "collection":
        endpoint = "/search/collection"
        query_params = {"query": title, "include_adult": "false"}
        tmdb_entity = "collection"
        response_media_type = "collection"
    elif media_type == "person":
        endpoint = "/search/person"
        query_params = {"query": title, "include_adult": "false"}
        tmdb_entity = "person"
        response_media_type = "person"
    else:
        endpoint = "/search/movie"
        query_params = {"query": title, "include_adult": "false"}
        if year:
            query_params["year"] = year
        tmdb_entity = "movie"
        response_media_type = "movie"

    try:
        response = http_requests.get(
            f"https://api.themoviedb.org/3{endpoint}",
            params={"api_key": tmdb_api_key, **query_params},
            timeout=20,
        )
        note_tmdb_response(response)
        response.raise_for_status()
        tmdb_data = response.json()
    except http_requests.RequestException as exc:
        raise HTTPException(status_code=502, detail=f"TMDB search failed: {exc}")

    results = tmdb_data.get("results") if isinstance(tmdb_data, dict) else []
    if not isinstance(results, list):
        results = []

    # For person searches, build candidates directly without external ID lookups
    if media_type == "person":
        candidates = []
        for item in results[:10]:
            if not isinstance(item, dict):
                continue
            tmdb_id = item.get("id")
            if not isinstance(tmdb_id, int):
                continue
            candidate_title = str(item.get("name") or "").strip()
            if not candidate_title:
                continue
            # Persons use profile_path for their image
            profile_path = item.get("profile_path")
            poster_url = f"https://image.tmdb.org/t/p/w185{profile_path}" if isinstance(profile_path, str) and profile_path else None
            candidates.append({
                "tmdb_id": tmdb_id,
                "tvdb_id": None,
                "imdb_id": None,
                "title": candidate_title,
                "year": None,
                "poster_url": poster_url,
                "overview": str(item.get("known_for_department") or "").strip(),
                "popularity": float(item.get("popularity") or 0),
                "media_type": "person",
                "match_reason": "person_result",
            })
        log_info(LogTags.UNMATCHED, f"TMDB person search for '{title}': {len(candidates)} candidates")
        return {"candidates": candidates}

    tmdb_ext_cache: Dict[int, Dict[str, Any]] = {}

    def fetch_external_ids(tmdb_id: int) -> Dict[str, Any]:
        if tmdb_id in tmdb_ext_cache:
            return tmdb_ext_cache[tmdb_id]
        if tmdb_entity == "collection":
            tmdb_ext_cache[tmdb_id] = {}
            return {}
        try:
            ext_resp = http_requests.get(
                f"https://api.themoviedb.org/3/{tmdb_entity}/{tmdb_id}/external_ids",
                params={"api_key": tmdb_api_key},
                timeout=12,
            )
            note_tmdb_response(ext_resp)
            ext_resp.raise_for_status()
            ext_data = ext_resp.json()
            if isinstance(ext_data, dict):
                tmdb_ext_cache[tmdb_id] = ext_data
                return ext_data
        except http_requests.RequestException:
            pass
        tmdb_ext_cache[tmdb_id] = {}
        return {}

    def resolve_by_id() -> Optional[Dict[str, Any]]:
        """Resolve the exact TMDB entity from a carried tmdb/tvdb/imdb id.

        Direct tmdb_id lookup is exact and language-independent. Falling back to
        /find with tvdb_id/imdb_id matches on the stable numeric id, so foreign
        titles (TVDB English name absent from TMDB) still resolve correctly.
        """
        req_tmdb = payload.tmdb_id if isinstance(payload.tmdb_id, int) else None
        req_tvdb = payload.tvdb_id if isinstance(payload.tvdb_id, int) else None
        req_imdb = payload.imdb_id.strip() if isinstance(payload.imdb_id, str) and payload.imdb_id.strip() else None
        if not (req_tmdb or req_tvdb or req_imdb):
            return None

        detail: Optional[Dict[str, Any]] = None
        if req_tmdb:
            try:
                resp = http_requests.get(
                    f"https://api.themoviedb.org/3/{tmdb_entity}/{req_tmdb}",
                    params={"api_key": tmdb_api_key},
                    timeout=12,
                )
                note_tmdb_response(resp)
                resp.raise_for_status()
                data = resp.json()
                if isinstance(data, dict) and isinstance(data.get("id"), int):
                    detail = data
            except http_requests.RequestException:
                detail = None
        # Collections have no tvdb/imdb external ids; /find only supports movie/tv.
        if detail is None and tmdb_entity != "collection" and (req_tvdb or req_imdb):
            external_source, external_id = ("imdb_id", req_imdb) if req_imdb else ("tvdb_id", str(req_tvdb))
            try:
                resp = http_requests.get(
                    f"https://api.themoviedb.org/3/find/{external_id}",
                    params={"api_key": tmdb_api_key, "external_source": external_source},
                    timeout=12,
                )
                note_tmdb_response(resp)
                resp.raise_for_status()
                find_data = resp.json()
                if isinstance(find_data, dict):
                    preferred = find_data.get("tv_results" if tmdb_entity == "tv" else "movie_results")
                    hits = preferred if isinstance(preferred, list) and preferred else (
                        (find_data.get("movie_results") or []) + (find_data.get("tv_results") or [])
                    )
                    if isinstance(hits, list) and hits and isinstance(hits[0], dict):
                        detail = hits[0]
            except http_requests.RequestException:
                detail = None

        if not isinstance(detail, dict) or not isinstance(detail.get("id"), int):
            return None

        resolved_id = int(detail["id"])
        ext = fetch_external_ids(resolved_id)
        imdb_out = ext.get("imdb_id") if isinstance(ext.get("imdb_id"), str) else req_imdb
        tvdb_out = ext.get("tvdb_id") if isinstance(ext.get("tvdb_id"), int) else req_tvdb
        candidate_title = str(detail.get("title") or detail.get("name") or "").strip()
        release_text = str(detail.get("release_date") or detail.get("first_air_date") or "").strip()
        release_year = int(release_text[:4]) if len(release_text) >= 4 and release_text[:4].isdigit() else None
        poster_path = detail.get("poster_path")
        poster_url = f"https://image.tmdb.org/t/p/w185{poster_path}" if isinstance(poster_path, str) and poster_path else None
        return {
            "tmdb_id": resolved_id,
            "tvdb_id": tvdb_out,
            "imdb_id": imdb_out,
            "title": candidate_title,
            "year": release_year,
            "poster_url": poster_url,
            "overview": str(detail.get("overview") or "").strip(),
            "popularity": float(detail.get("popularity") or 0),
            "media_type": response_media_type,
            "match_reason": "id_exact",
            "auto_matched": True,
        }

    # Score and sort results using fuzzy title + year matching
    scored = _tmdb_score_candidates(title, year, results[:10])

    candidates = []
    for entry in scored:
        item = entry["candidate"]
        reason = entry["reason"]
        tmdb_id = item.get("id")
        if not isinstance(tmdb_id, int):
            continue
        ext = fetch_external_ids(tmdb_id)
        imdb_id = ext.get("imdb_id") if isinstance(ext.get("imdb_id"), str) else None
        tvdb_raw = ext.get("tvdb_id")
        tvdb_id = tvdb_raw if isinstance(tvdb_raw, int) else None
        candidate_title = str(item.get("title") or item.get("name") or "").strip()
        release_text = str(item.get("release_date") or item.get("first_air_date") or "").strip()
        release_year = int(release_text[:4]) if len(release_text) >= 4 and release_text[:4].isdigit() else None
        poster_path = item.get("poster_path")
        poster_url = f"https://image.tmdb.org/t/p/w185{poster_path}" if isinstance(poster_path, str) and poster_path else None
        candidates.append({
            "tmdb_id": tmdb_id,
            "tvdb_id": tvdb_id,
            "imdb_id": imdb_id,
            "title": candidate_title,
            "year": release_year,
            "poster_url": poster_url,
            "overview": str(item.get("overview") or "").strip(),
            "popularity": float(item.get("popularity") or 0),
            "media_type": response_media_type,
            "match_reason": reason,
            "auto_matched": False,
        })

    # Pin the exact id-resolved entity (from carried *arr refs) to the top so the
    # UI can preselect it; drop any duplicate from the fuzzy title results.
    id_candidate = resolve_by_id()
    if id_candidate:
        candidates = [id_candidate] + [c for c in candidates if c.get("tmdb_id") != id_candidate["tmdb_id"]]

    log_info(LogTags.UNMATCHED, f"TMDB search for '{title}' ({media_type}): {len(candidates)} candidates", year=year, auto_matched=bool(id_candidate))

    # TVDB fallback for shows: a carried tvdb_id TMDB couldn't resolve is looked up on TVDB even
    # when loose TMDB rows exist; the title search only runs when TMDB has no confident match.
    if media_type == "show" and payload.tvdb_fallback and not id_candidate:
        confident = any(c.get("match_reason") in _CONFIDENT_REASONS for c in candidates)
        req_tvdb = payload.tvdb_id if isinstance(payload.tvdb_id, int) else None
        if req_tvdb or not confident:
            known = {c.get("tvdb_id") for c in candidates if c.get("tvdb_id")}
            extra = [c for c in _tvdb_show_candidates(db, title, year, req_tvdb, search=not confident)
                     if c["tvdb_id"] not in known]
            if extra:
                candidates = _rank_candidates(candidates + extra)
    return {"candidates": candidates}


# ---------------------------------------------------------------------------
# Manual Media Entries
# ---------------------------------------------------------------------------

class ManualMediaCreateRequest(BaseModel):
    title: str
    year: Optional[int] = None
    media_type: str  # 'movie' or 'series'
    seasons_count: Optional[int] = None  # for series: generates seasons [1..N]
    include_specials: Optional[bool] = False  # prepend season 0 to the list
    tmdb_id: Optional[int] = None
    tvdb_id: Optional[int] = None
    imdb_id: Optional[str] = None


@router.get("/manual-media")
def list_manual_media(db: Session = Depends(get_db)) -> Dict[str, Any]:
    """Return all manually added media entries."""
    entries = db.query(ManualMediaEntry).order_by(ManualMediaEntry.created_at.asc()).all()
    result = []
    for entry in entries:
        seasons = []
        if entry.seasons_json:
            try:
                seasons = json.loads(entry.seasons_json)
            except Exception:
                pass
        result.append({
            "id": entry.id,
            "title": entry.title,
            "year": entry.year,
            "media_type": entry.media_type,
            "tmdb_id": entry.tmdb_id,
            "tvdb_id": entry.tvdb_id,
            "imdb_id": entry.imdb_id,
            "seasons": seasons,
            "created_at": entry.created_at.isoformat() if entry.created_at else None,
        })
    return {"entries": result}


@router.post("/manual-media")
def add_manual_media(
    payload: ManualMediaCreateRequest,
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Add a manual media entry. For TV series, seasons are generated from seasons_count."""
    title = (payload.title or "").strip()
    if not title:
        raise HTTPException(status_code=400, detail="title is required")

    media_type = (payload.media_type or "").strip().lower()
    if media_type not in {"movie", "series"}:
        raise HTTPException(status_code=400, detail="media_type must be 'movie' or 'series'")

    seasons_json: Optional[str] = None
    if media_type == "series" and payload.seasons_count and payload.seasons_count > 0:
        season_numbers = list(range(1, payload.seasons_count + 1))
        if payload.include_specials:
            season_numbers = [0] + season_numbers
        seasons_json = json.dumps(season_numbers)
    elif media_type == "series" and payload.include_specials:
        # Specials only, no regular seasons
        seasons_json = json.dumps([0])

    entry = ManualMediaEntry(
        title=title,
        year=payload.year,
        media_type=media_type,
        tmdb_id=payload.tmdb_id,
        tvdb_id=payload.tvdb_id,
        imdb_id=payload.imdb_id,
        seasons_json=seasons_json,
    )
    db.add(entry)
    db.commit()
    db.refresh(entry)

    seasons = json.loads(seasons_json) if seasons_json else []
    log_user_action(
        f"Added manual media entry: '{title}' ({media_type})",
        seasons_count=payload.seasons_count,
        media_type=media_type,
    )

    return {
        "success": True,
        "entry": {
            "id": entry.id,
            "title": entry.title,
            "year": entry.year,
            "media_type": entry.media_type,
            "tmdb_id": entry.tmdb_id,
            "tvdb_id": entry.tvdb_id,
            "imdb_id": entry.imdb_id,
            "seasons": seasons,
            "created_at": entry.created_at.isoformat() if entry.created_at else None,
        },
    }


@router.delete("/manual-media/{entry_id}")
def delete_manual_media(entry_id: int, db: Session = Depends(get_db)) -> Dict[str, Any]:
    """Delete a manual media entry by ID."""
    entry = db.query(ManualMediaEntry).filter(ManualMediaEntry.id == entry_id).first()
    if not entry:
        raise HTTPException(status_code=404, detail="Entry not found")

    title = entry.title
    db.delete(entry)
    db.commit()

    log_user_action(f"Deleted manual media entry: '{title}' (id={entry_id})")
    return {"success": True, "deleted_id": entry_id}


def _normalize_flow_config(parsed: Any) -> Dict[str, Any]:
    """Coerce a raw stored flow config into the full, well-shaped step config."""
    default_step_config: Dict[str, Dict[str, bool]] = {
        "rename_assets": {"enabled": True, "stop_on_error": True},
        "border_replacer": {"enabled": False, "stop_on_error": True},
        "plex_upload": {"enabled": False, "stop_on_error": False},
    }
    default_idarr_config: Dict[str, Any] = {
        "enabled": False,
        "stop_on_error": False,
        "scope_indices": [],
        "sync_after_run": False,
    }
    default_cleanup_config: Dict[str, bool] = {"enabled": True, "delete_unknown": False}
    default_sync_config: Dict[str, bool] = {
        "enabled": True,
        "stop_on_error": True,
        "posters": True,
        "artwork": False,
    }
    default_detect_config: Dict[str, bool] = {
        "enabled": True,
        "stop_on_error": True,
    }

    if not isinstance(parsed, dict):
        return {
            "idarr": dict(default_idarr_config),
            "cleanup_assets": dict(default_cleanup_config),
            "sync_drives": dict(default_sync_config),
            "detect_unmatched": dict(default_detect_config),
            **{k: dict(v) for k, v in default_step_config.items()},
        }

    # Forward-map legacy split rename steps (rename_posters / rename_artwork) → unified rename_assets.
    if "rename_assets" not in parsed and ("rename_posters" in parsed or "rename_artwork" in parsed):
        legacy_posters = parsed.get("rename_posters") if isinstance(parsed.get("rename_posters"), dict) else {}
        legacy_artwork = parsed.get("rename_artwork") if isinstance(parsed.get("rename_artwork"), dict) else {}
        parsed = {
            **parsed,
            "rename_assets": {
                "enabled": bool(legacy_posters.get("enabled", False)) or bool(legacy_artwork.get("enabled", False)),
                "stop_on_error": bool(legacy_posters.get("stop_on_error", True)),
            },
        }

    normalized: Dict[str, Any] = {"idarr": dict(default_idarr_config)}
    idarr_value = parsed.get("idarr")
    if isinstance(idarr_value, dict):
        raw_indices = idarr_value.get("scope_indices") or []
        normalized["idarr"] = {
            "enabled": bool(idarr_value.get("enabled", False)),
            "stop_on_error": bool(idarr_value.get("stop_on_error", False)),
            "scope_indices": [int(i) for i in raw_indices if isinstance(i, int)],
            "sync_after_run": bool(idarr_value.get("sync_after_run", False)),
        }
    for key in default_step_config.keys():
        value = parsed.get(key)
        if isinstance(value, dict):
            normalized[key] = {
                "enabled": bool(value.get("enabled", default_step_config[key]["enabled"])),
                "stop_on_error": bool(value.get("stop_on_error", default_step_config[key]["stop_on_error"])),
            }
        else:
            normalized[key] = dict(default_step_config[key])
    sync_value = parsed.get("sync_drives")
    if isinstance(sync_value, dict):
        normalized["sync_drives"] = {
            "enabled": bool(sync_value.get("enabled", True)),
            "stop_on_error": bool(sync_value.get("stop_on_error", True)),
            # Configs saved before artwork drives existed have neither key. Posters
            # default on (that's what the step always did); artwork is opt-in, matching
            # the Asset Renamer's Include selector.
            "posters": bool(sync_value.get("posters", True)),
            "artwork": bool(sync_value.get("artwork", False)),
        }
    else:
        normalized["sync_drives"] = dict(default_sync_config)

    detect_value = parsed.get("detect_unmatched")
    if isinstance(detect_value, dict):
        # One slot-aware pass covers posters AND artwork — no per-asset toggle here.
        normalized["detect_unmatched"] = {
            "enabled": bool(detect_value.get("enabled", True)),
            "stop_on_error": bool(detect_value.get("stop_on_error", True)),
        }
    else:
        normalized["detect_unmatched"] = dict(default_detect_config)

    cleanup_value = parsed.get("cleanup_assets")
    if isinstance(cleanup_value, dict):
        normalized["cleanup_assets"] = {
            "enabled": bool(cleanup_value.get("enabled", False)),
            "delete_unknown": bool(cleanup_value.get("delete_unknown", False)),
        }
    else:
        normalized["cleanup_assets"] = dict(default_cleanup_config)
    return normalized


@router.get("/flow/config")
def get_flow_config(db: Session = Depends(get_db)) -> Dict[str, Any]:
    try:
        flow_setting = get_setting(db, SETTING_POSTER_FLOW_CONFIG)
        parsed = json.loads(flow_setting.value) if flow_setting else {}
        return _normalize_flow_config(parsed)

    except Exception as e:
        log_error(LogTags.WORKFLOW, f"Error getting flow config: {e}\n{traceback.format_exc()}")
        raise HTTPException(status_code=500, detail="Error getting flow config")


@router.post("/flow/config")
def save_flow_config(
    flow_config: FlowConfig,
    db: Session = Depends(get_db)
) -> Dict[str, bool]:
    try:
        flow_data = flow_config.model_dump()

        upsert_setting(db, SETTING_POSTER_FLOW_CONFIG, json.dumps(flow_data))

        db.commit()
        log_user_action("Saved flow configuration")
        return {"success": True}

    except Exception as e:
        db.rollback()
        log_error(LogTags.WORKFLOW, f"Error saving flow config: {e}\n{traceback.format_exc()}")
        raise HTTPException(status_code=500, detail="Error saving flow config")


def _workflow_to_response(wf: Workflow) -> Dict[str, Any]:
    try:
        config = _normalize_flow_config(json.loads(wf.config))
    except (ValueError, TypeError):
        config = _normalize_flow_config({})
    return {"id": wf.id, "name": wf.name, "is_default": bool(wf.is_default), "config": config}


@router.get("/workflows", response_model=List[WorkflowResponse])
def get_workflows(db: Session = Depends(get_db)) -> List[Dict[str, Any]]:
    return [_workflow_to_response(wf) for wf in list_workflows(db)]


@router.post("/workflows", response_model=WorkflowResponse)
def create_workflow(payload: WorkflowCreateRequest, db: Session = Depends(get_db)) -> Dict[str, Any]:
    name = (payload.name or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="Workflow name is required")
    try:
        config_data = payload.config.model_dump() if payload.config is not None else default_flow_config()
        is_first = db.query(Workflow).count() == 0
        wf = Workflow(name=name, config=json.dumps(config_data), is_default=is_first)
        db.add(wf)
        db.commit()
        db.refresh(wf)
        log_user_action(f"Created workflow '{name}'")
        return _workflow_to_response(wf)
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        log_error(LogTags.WORKFLOW, f"Error creating workflow: {e}\n{traceback.format_exc()}")
        raise HTTPException(status_code=500, detail="Error creating workflow")


@router.put("/workflows/{workflow_id}", response_model=WorkflowResponse)
def update_workflow(workflow_id: int, payload: WorkflowUpdateRequest, db: Session = Depends(get_db)) -> Dict[str, Any]:
    wf = get_workflow(db, workflow_id)
    if not wf:
        raise HTTPException(status_code=404, detail="Workflow not found")
    try:
        if payload.name is not None:
            name = payload.name.strip()
            if not name:
                raise HTTPException(status_code=400, detail="Workflow name cannot be empty")
            wf.name = name
        if payload.config is not None:
            wf.config = json.dumps(payload.config.model_dump())
        if payload.is_default is True:
            db.query(Workflow).filter(Workflow.id != wf.id).update({Workflow.is_default: False})
            wf.is_default = True
        db.commit()
        db.refresh(wf)
        log_user_action(f"Saved workflow '{wf.name}'")
        return _workflow_to_response(wf)
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        log_error(LogTags.WORKFLOW, f"Error updating workflow {workflow_id}: {e}\n{traceback.format_exc()}")
        raise HTTPException(status_code=500, detail="Error updating workflow")


@router.delete("/workflows/{workflow_id}")
def delete_workflow(workflow_id: int, db: Session = Depends(get_db)) -> Dict[str, Any]:
    wf = get_workflow(db, workflow_id)
    if not wf:
        raise HTTPException(status_code=404, detail="Workflow not found")
    if db.query(Workflow).count() <= 1:
        raise HTTPException(status_code=400, detail="Cannot delete the only workflow")
    try:
        was_default = bool(wf.is_default)
        name = wf.name
        db.delete(wf)
        db.flush()
        if was_default:
            replacement = db.query(Workflow).order_by(Workflow.id.asc()).first()
            if replacement:
                replacement.is_default = True
        db.commit()
        log_user_action(f"Deleted workflow '{name}'")
        return {"success": True}
    except Exception as e:
        db.rollback()
        log_error(LogTags.WORKFLOW, f"Error deleting workflow {workflow_id}: {e}\n{traceback.format_exc()}")
        raise HTTPException(status_code=500, detail="Error deleting workflow")


@router.post("/flow/run")
def run_flow(
    payload: Optional[FlowRunRequest] = None,
    db: Session = Depends(get_db)
) -> Dict[str, Any]:
    global _flow_running, _flow_started_at

    with _flow_lock:
        if _flow_running:
            lock_age_seconds = (datetime.now(timezone.utc) - _flow_started_at).total_seconds() if _flow_started_at else 0

            running_jobs = db.query(Job).filter(
                Job.job_type == JOB_TYPE_POSTER_WORKFLOW,
                Job.status.in_(JOB_STATUSES_ACTIVE)
            ).all()

            if not running_jobs:
                log_warning(LogTags.WORKFLOW, "Stale lock detected - no running jobs found. Clearing lock.", lock_held_for=f"{lock_age_seconds:.1f}s")
                _flow_running = False
                _flow_started_at = None
            elif lock_age_seconds > 900:
                log_error(LogTags.WORKFLOW, f"Lock held for {lock_age_seconds / 60:.1f} minutes - forcing release", running_jobs=[j.id for j in running_jobs])
                _flow_running = False
                _flow_started_at = None
            else:
                running_job_ids = [j.id for j in running_jobs]
                log_warning(LogTags.WORKFLOW, f"Workflow already running: Job(s) {running_job_ids}", lock_age=f"{lock_age_seconds:.1f}s")
                raise HTTPException(
                    status_code=409,
                    detail="Workflow is already running. Please wait for it to complete before starting another."
                )

        _flow_running = True
        _flow_started_at = datetime.now(timezone.utc)

    try:
        dry_run = payload.dry_run if payload else False
        workflow_id = payload.workflow_id if payload else None
        flow_config_override = get_workflow_config(db, workflow_id)

        job = create_job(
            db,
            job_type=JOB_TYPE_POSTER_WORKFLOW,
            status=JOB_STATUS_PENDING,
            message="Workflow pending (dry run)..." if dry_run else "Workflow pending...",
        )
        job_id = job.id

        log_job_queued(LogTags.WORKFLOW, "Workflow", job_id)

        def release_flow_lock() -> None:
            global _flow_running, _flow_started_at
            with _flow_lock:
                _flow_running = False
                _flow_started_at = None

        job_queue.submit(run_flow_background_job, job_id, job_id, dry_run, release_flow_lock, config_override=flow_config_override)

        return job_started_response(
            job_id,
            "Workflow queued in background. Monitor progress via job status.",
        )

    except Exception as e:
        with _flow_lock:
            _flow_running = False
            _flow_started_at = None
        log_error(LogTags.WORKFLOW, f"Failed to start workflow: {e}\n{traceback.format_exc()}")
        raise HTTPException(status_code=500, detail="Failed to start workflow")
