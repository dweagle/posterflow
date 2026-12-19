from contextlib import contextmanager
import filecmp
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shutil
import time
import traceback
from typing import Any, Callable, Dict, Iterator, List, NamedTuple, Optional, Tuple

from sqlalchemy import func, or_, text
from sqlalchemy.orm import Session

from core.job_queue import job_queue
from core.logging import (
    LogTags,
    add_job_log_handler,
    log_debug,
    log_error,
    log_info,
    log_section_end,
    log_section_start,
    log_success,
    log_warning,
    remove_job_log_handler,
)
from database import SessionLocal
from models.artwork_drive import ARTWORK_TYPES, ITEM_ARTWORK_TYPES
from models.drive import Drive
from models.setting import get_setting, upsert_setting, get_setting_value
from util.poster_settings import get_asset_include, get_poster_destination, placed_by_border_pass
from util.posters.scanner import card_key, is_artwork_file
from models.job import (
    Job,
    JOB_STATUS_RUNNING,
    JOB_STATUS_COMPLETED,
    JOB_STATUS_FAILED,
    JOB_STATUSES_ACTIVE,
    JOB_TYPE_ASSET_UPLOAD_WEBHOOK,
    create_job,
    format_start_message,
    format_complete_message,
    update_job_state,
    finalize_job_cancelled,
)
from core.job_cancel import JobCancelled, check_cancelled
from models.poster import Poster
from services.border_replacer import BorderReplacerService
from services.notifications import send_notification, send_major_error_notification
from services.poster_borders import forget_borders
from services.asset_renamer import AssetRenamerService
from services.asset_upload import (
    AssetUploadService,
    empty_unmatched_reasons,
    artwork_summary_lines,
    format_outcome_breakdown,
    format_unmatched_reasons,
)
from util.constants import POSTER_ID_PATTERN
from util.data.normalization import normalize_titles
from util.media_server.instances import server_label as media_server_label
from util.media_types import SHOW_PART_TYPES

# Regex to extract edition title from a Radarr-style folder token like {edition-Extended Cut}
_RADARR_EDITION_TOKEN_RE = re.compile(r"\{edition-([^}]+)\}", re.IGNORECASE)


def _extract_edition_from_radarr_path(path: str) -> Optional[str]:
    """Return the edition title embedded in a Radarr file path as an {edition-*} token, or None."""
    if not path:
        return None
    m = _RADARR_EDITION_TOKEN_RE.search(path)
    return m.group(1).strip() if m else None


SETTING_POSTER_DRIVE_PRIORITY = "poster_drive_priority"
SETTING_PLEX_WEBHOOK_DEDUPE_CACHE = "plex_webhook_dedupe_cache"
SETTING_PLEX_WEBHOOK_ENABLED = "plex_webhook_enabled"
SETTING_PLEX_WEBHOOK_REMOVE_OVERLAY_LABEL = "plex_webhook_remove_overlay_label"
SETTING_PLEX_WEBHOOK_ARTWORK = "plex_webhook_artwork"
SETTING_ASSET_UPLOAD_ARTWORK = "asset_upload_artwork"
SETTING_PLEX_WEBHOOK_CARDS = "plex_webhook_cards"
SETTING_ASSET_UPLOAD_CARDS = "asset_upload_cards"
SETTING_PLEX_WEBHOOK_RENAME_THEN_UPLOAD = "plex_webhook_rename_then_upload"
SETTING_PLEX_WEBHOOK_ADOPT_EXISTING_PROCESSED = "plex_webhook_adopt_existing_processed"
SETTING_PLEX_WEBHOOK_RETRY_ATTEMPTS = "plex_webhook_retry_attempts"
SETTING_PLEX_WEBHOOK_RETRY_DELAY_SECONDS = "plex_webhook_retry_delay_seconds"
SETTING_PLEX_WEBHOOK_STATS = "plex_webhook_stats"
SETTING_PLEX_LIBRARY_CONFIG = "plex_library_config"
SETTING_ASSET_UPLOAD_LIBRARY_OVERRIDE = "asset_upload_library_override"
SETTING_ASSET_UPLOAD_MANUAL_DRY_RUN = "asset_upload_manual_dry_run"
SETTING_ASSET_UPLOAD_MANUAL_REAPPLY = "asset_upload_manual_reapply"
SETTING_ASSET_UPLOAD_MANUAL_REMOVE_OVERLAY_LABEL = "asset_upload_manual_remove_overlay_label"
SETTING_ASSET_UPLOAD_MANUAL_RENAME_BEFORE_UPLOAD = "asset_upload_manual_rename_before_upload"
SETTING_ASSET_UPLOAD_MANUAL_SYNC_BEFORE_UPLOAD = "asset_upload_manual_sync_before_upload"
SETTING_ASSET_UPLOAD_MANUAL_BORDER_BEFORE_UPLOAD = "asset_upload_manual_border_before_upload"
SETTING_ASSET_UPLOAD_MANUAL_UPLOAD_DELAY_MS = "asset_upload_manual_upload_delay_ms"
SETTING_PLEX_WEBHOOK_UPLOAD_DELAY_MS = "plex_webhook_upload_delay_ms"
PLEX_WEBHOOK_DEDUPE_WINDOW_SECONDS = 600
PLEX_WEBHOOK_RETRY_ATTEMPTS = 10
PLEX_WEBHOOK_RETRY_DELAY_SECONDS = 30
PLEX_WEBHOOK_RETRY_ATTEMPTS_MAX = 20
PLEX_WEBHOOK_RETRY_DELAY_SECONDS_MAX = 120
# A webhook job starts once a media server has the item ready, and looks for that every few seconds.
# This is the longest it waits after the webhook arrived; Jellyfin alone takes about 60s to notice a file.
PLEX_WEBHOOK_SETTLE_SECONDS = 90
PLEX_WEBHOOK_SETTLE_POLL_SECONDS = 5


def _load_priority_source_dirs(db: Session) -> tuple[list[str], Optional[str]]:
    source_dir_context, source_dirs_error = _load_priority_source_dir_context(db)
    if source_dirs_error:
        return [], source_dirs_error
    return [entry["path"] for entry in source_dir_context], None


def _load_priority_source_dir_context(db: Session) -> tuple[list[Dict[str, Any]], Optional[str]]:
    priority_setting = get_setting(db, SETTING_POSTER_DRIVE_PRIORITY)
    if not priority_setting or not priority_setting.value:
        return [], "No drive priority configured. Configure in Asset Manager → Drive Priority tab."

    try:
        priority_payload = json.loads(priority_setting.value)
    except json.JSONDecodeError:
        return [], "Drive priority configuration is invalid. Reconfigure in Asset Manager → Drive Priority tab."

    if not isinstance(priority_payload, dict):
        return [], "Drive priority configuration is invalid. Reconfigure in Asset Manager → Drive Priority tab."

    raw_drive_ids = priority_payload.get("drive_ids", [])
    if not isinstance(raw_drive_ids, list) or not raw_drive_ids:
        return [], "Drive priority list is empty. Add source drives in Asset Manager → Drive Priority tab."

    drive_ids: list[int] = [int(drive_id) for drive_id in raw_drive_ids if isinstance(drive_id, int)]
    if not drive_ids:
        return [], "Drive priority list has no valid drive IDs. Reconfigure in Asset Manager → Drive Priority tab."

    drives = (
        db.query(Drive)
        .filter(
            Drive.id.in_(drive_ids),
            Drive.subscribed == True,
        )
        .all()
    )
    if not drives:
        return [], "No subscribed drives found in drive priority list. Subscribe drives and retry."

    drives_by_id = {drive.id: drive for drive in drives}
    source_dir_context = []
    for drive_id in drive_ids:
        drive = drives_by_id.get(drive_id)
        if not drive:
            continue

        drive_type = "custom" if drive.is_custom else str(drive.style_type).strip().lower()
        source_dir_context.append(
            {
                "drive_id": drive.id,
                "gdrive_id": drive.drive_id,
                "drive_name": drive.name,
                "drive_type": drive_type,
                "path": str(drive.get_local_path()),
            }
        )

    if not source_dir_context:
        return [], "No valid source folders found from drive priority list."

    return source_dir_context, None


def _coerce_webhook_retry_int(value: Any, *, default: int, minimum: int, maximum: int) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    if parsed < minimum:
        return minimum
    if parsed > maximum:
        return maximum
    return parsed


def _calculate_scaled_progress(
    *,
    processed: int,
    total: int,
    progress_start: int,
    progress_end: int,
    last_progress: int,
) -> tuple[int, int]:
    normalized_total = max(total, 1)
    ratio = min(max(processed / normalized_total, 0.0), 1.0)
    scaled_progress = int(progress_start + ratio * (progress_end - progress_start))
    next_progress = max(last_progress, min(scaled_progress, progress_end))
    return normalized_total, next_progress


def _mark_job_failed(
    db: Session,
    *,
    job_id: int,
    completion_label: str,
    error_message: str,
    failure_context: str,
) -> None:
    try:
        db.rollback()
        job = db.query(Job).filter(Job.id == job_id).first()
        if job:
            update_job_state(
                db,
                job,
                status=JOB_STATUS_FAILED,
                progress=100,
                message=f"{completion_label}: {error_message}" if error_message else completion_label,
                error=error_message,
                completed_at=datetime.now(timezone.utc),
            )
    except Exception as commit_error:
        log_error(LogTags.UPLOADER, f"Failed to update {failure_context} job status: {commit_error}\n{traceback.format_exc()}")
        db.rollback()


def _run_webhook_preupload_rename_pass(
    db: Session,
    job: Job,
    parsed_payload: Dict[str, Any],
    dry_run: bool = False,
    service: Any = None,
    artwork: bool = False,  # the job sends artwork, so the title's is placed with its posters
) -> Dict[str, Any]:
    summary: Dict[str, Any] = {
        "fast_path_skipped": False,
        "rename": {
            "attempted": False,
            "success": False,
            "matched": 0,
            "movies": 0,
            "shows": 0,
            "collections": 0,
        },
        "border": {
            "attempted": False,
            "success": False,
            "changed": 0,
            "skipped": 0,
            "enabled": False,
            "dry_run": dry_run,
        },
        "tmp_promotion": {
            "attempted": False,
            "copied": 0,
            "skipped": 0,
            "errors": 0,
            "dry_run_skipped": False,
        },
    }

    destination_dir = get_poster_destination(db)

    _source_dir_ctx, source_dirs_error = _load_priority_source_dir_context(db)
    if source_dirs_error:
        log_warning(
            LogTags.UPLOADER,
            f"Webhook rename-then-upload source discovery failed; skipping rename prep: {source_dirs_error}",
        )
        summary["source_error"] = source_dirs_error
        return summary
    source_dirs = [entry["path"] for entry in _source_dir_ctx]
    allowed_gdrive_ids = [entry["gdrive_id"] for entry in _source_dir_ctx if entry.get("gdrive_id")]

    destination_assets_cache: Optional[list[Dict[str, Any]]] = None

    def _get_destination_assets(force_refresh: bool = False) -> list[Dict[str, Any]]:
        nonlocal destination_assets_cache
        if destination_assets_cache is not None and not force_refresh:
            return destination_assets_cache

        try:
            # The job's own service has scanned the placed posters already
            reuse = getattr(service, "_get_local_assets", None)
            if callable(reuse):
                destination_assets_cache = reuse(Path(destination_dir))
            else:
                destination_assets_cache = AssetUploadService(db)._discover_local_assets(Path(destination_dir))
        except Exception:
            destination_assets_cache = []
        return destination_assets_cache

    def _target_id_keys(payload: Dict[str, Any]) -> set[str]:
        keys: set[str] = set()
        tmdb_id = payload.get("tmdb_id")
        tvdb_id = payload.get("tvdb_id")
        imdb_id = payload.get("imdb_id")
        if isinstance(tmdb_id, int):
            keys.add(f"tmdb:{tmdb_id}")
        if isinstance(tvdb_id, int):
            keys.add(f"tvdb:{tvdb_id}")
        if isinstance(imdb_id, str) and imdb_id.strip():
            keys.add(f"imdb:{imdb_id.strip().lower()}")
        return keys

    def _asset_id_keys_from_path(path_value: str) -> set[str]:
        matches = POSTER_ID_PATTERN.findall(path_value)
        if not matches:
            return set()
        return {f"{source.strip().lower()}:{value.strip().lower()}" for source, value in matches}

    def _destination_has_exact_target_asset() -> bool:
        target_ids = _target_id_keys(parsed_payload)
        if not target_ids:
            return False

        media_type = str(parsed_payload.get("media_type") or "").strip().lower()
        season_number = parsed_payload.get("season_number")

        destination_assets = _get_destination_assets()

        exact_id_assets = [
            asset
            for asset in destination_assets
            if bool(target_ids & _asset_id_keys_from_path(str(asset.get("path") or "")))
        ]
        if not exact_id_assets:
            return False

        if media_type == "movie":
            return any(asset.get("asset_type") == "main" for asset in exact_id_assets)
        if media_type == "show":
            if isinstance(season_number, int):
                return any(
                    asset.get("asset_type") == "season" and asset.get("season_number") == season_number
                    for asset in exact_id_assets
                )
            return any(asset.get("asset_type") == "main" for asset in exact_id_assets)
        return any(asset.get("asset_type") == "main" for asset in exact_id_assets)

    def _destination_has_basic_target_asset() -> bool:
        media_type = str(parsed_payload.get("media_type") or "").strip().lower()
        season_number = parsed_payload.get("season_number")

        target_title = str(parsed_payload.get("title") or "").strip()
        target_year = parsed_payload.get("year")
        title_keys: set[str] = set()
        if target_title:
            title_keys.add(normalize_titles(target_title))
            if isinstance(target_year, int):
                title_keys.add(normalize_titles(f"{target_title} ({target_year})"))

        if not title_keys:
            return False

        destination_assets = _get_destination_assets()

        matching_assets = [
            asset
            for asset in destination_assets
            if str(asset.get("media_key") or "").strip() in title_keys
        ]

        # Exclude assets whose folder_year differs from the webhook year to avoid
        # false positives from normalized-title collisions (e.g. "Hairspray (2007)"
        # satisfying a check for "Hairspray (1988)").
        if isinstance(target_year, int):
            matching_assets = [
                a for a in matching_assets
                if a.get("folder_year") is None or a.get("folder_year") == target_year
            ]

        if not matching_assets:
            return False

        if media_type == "movie":
            return any(asset.get("asset_type") == "main" for asset in matching_assets)

        if media_type == "show":
            if isinstance(season_number, int):
                return any(
                    asset.get("asset_type") == "season" and int(asset.get("season_number") or -1) == season_number
                    for asset in matching_assets
                )
            return any(asset.get("asset_type") == "main" for asset in matching_assets)

        return any(asset.get("asset_type") == "main" for asset in matching_assets)

    def _source_target_is_unchanged_since_last_processed() -> bool:
        tmdb_id = parsed_payload.get("tmdb_id")
        tvdb_id = parsed_payload.get("tvdb_id")
        imdb_id = parsed_payload.get("imdb_id")

        id_filters = []
        if isinstance(tmdb_id, int):
            id_filters.append(Poster.file_path.ilike(f"%{{tmdb-{tmdb_id}}}%"))
        if isinstance(tvdb_id, int):
            id_filters.append(Poster.file_path.ilike(f"%{{tvdb-{tvdb_id}}}%"))
        if isinstance(imdb_id, str) and imdb_id.strip():
            id_filters.append(Poster.file_path.ilike(f"%{{imdb-{imdb_id.strip()}}}%"))

        if not id_filters or not allowed_gdrive_ids:
            return False

        candidates = (
            db.query(Poster)
            .filter(
                Poster.drive_id.in_(allowed_gdrive_ids),
                or_(*id_filters),
            )
            .all()
        )

        if not candidates:
            return False

        media_type = str(parsed_payload.get("media_type") or "").strip().lower()
        season_number = parsed_payload.get("season_number")

        if media_type == "show":
            filtered = []
            for poster in candidates:
                stem = Path(poster.file_path).stem.lower()
                if isinstance(season_number, int):
                    season_match = re.search(r"season\s*0*(\d+)", stem)
                    if season_match and int(season_match.group(1)) == season_number:
                        filtered.append(poster)
                else:
                    if not re.match(r"season\s*\d+", stem):
                        filtered.append(poster)
            candidates = filtered

        if len(candidates) != 1:
            return False

        source_poster = candidates[0]
        if source_poster.last_processed is None:
            return False

        source_file = source_poster.file_path
        try:
            current_mtime = float(os.path.getmtime(source_file))
        except Exception:
            return False

        if source_poster.file_mtime is not None and abs(float(source_poster.file_mtime) - current_mtime) > 0.0001:
            return False

        current_mtime_dt = datetime.fromtimestamp(current_mtime, timezone.utc)
        return current_mtime_dt <= source_poster.last_processed

    if _destination_has_exact_target_asset() and _source_target_is_unchanged_since_last_processed():
        summary["fast_path_skipped"] = True
        log_info(
            LogTags.UPLOADER,
            "Webhook pre-upload fast-path: exact target already current; skipping rename/border prep",
            title=parsed_payload.get("title"),
            media_type=parsed_payload.get("media_type"),
            season_number=parsed_payload.get("season_number"),
        )
        return summary

    adopt_existing_processed = _is_webhook_adopt_existing_processed_enabled(db)
    if adopt_existing_processed and _destination_has_basic_target_asset():
        summary["fast_path_skipped"] = True
        log_info(
            LogTags.UPLOADER,
            "Webhook pre-upload adopt-existing fast-path: destination already has target asset; skipping rename/border prep",
            title=parsed_payload.get("title"),
            media_type=parsed_payload.get("media_type"),
            season_number=parsed_payload.get("season_number"),
        )
        return summary

    update_job_state(
        db,
        job,
        status=JOB_STATUS_RUNNING,
        message=format_start_message("webhook upload", qualifier=f"for {parsed_payload.get('title') or 'item'}"),
        progress=8,
    )
    log_info(
        LogTags.UPLOADER,
        "Webhook rename-then-upload enabled: running pre-upload rename pass",
        title=parsed_payload.get("title"),
        media_type=parsed_payload.get("media_type"),
        source_dirs=len(source_dirs),
        dry_run=dry_run,
    )

    rename_service = AssetRenamerService(db)
    summary["rename"]["attempted"] = True
    artwork_boxes, artwork_slot_filter = _title_artwork_for_rename(db, parsed_payload) if artwork else (None, None)
    rename_result = rename_service.rename_posters(
        source_dirs=source_dirs,
        destination_dir=destination_dir,
        action_type="copy",
        asset_folders=True,
        dry_run=dry_run,
        use_temp_folder=True,
        target_media_type=parsed_payload.get("media_type"),
        target_title=parsed_payload.get("title"),
        target_year=parsed_payload.get("year"),
        target_tmdb_id=parsed_payload.get("tmdb_id"),
        target_tvdb_id=parsed_payload.get("tvdb_id"),
        target_imdb_id=parsed_payload.get("imdb_id"),
        target_season_number=parsed_payload.get("season_number"),
        artwork_boxes=artwork_boxes,
        artwork_slot_filter=artwork_slot_filter,
    )

    auto_run_border_enabled = (
        str(get_setting(db, "auto_run_border").value if get_setting(db, "auto_run_border") else "false").lower()
        == "true"
    )
    # Posters the border pass placed are joined by one that went through it too.
    run_border_pass = auto_run_border_enabled or placed_by_border_pass(db)
    summary["border"]["enabled"] = run_border_pass
    staged_now = {os.path.normpath(str(path)) for path in rename_result.get("renamed_files") or []}

    def _promote_tmp_staging_to_destination() -> None:
        summary["tmp_promotion"]["attempted"] = True
        tmp_source_dir = os.path.join(destination_dir, "tmp")
        if not os.path.exists(tmp_source_dir):
            log_warning(
                LogTags.UPLOADER,
                "Webhook pre-upload tmp promotion skipped because tmp staging folder was not found",
                title=parsed_payload.get("title"),
                staging_dir=tmp_source_dir,
            )
            return

        copied_count = 0
        skipped_count = 0
        error_count = 0
        skipped_artwork = 0
        copied_files: List[str] = []

        # A placed poster is replaced only by a copy this pass staged; a missing one is always placed.
        for item in os.listdir(tmp_source_dir):
            src_path = os.path.join(tmp_source_dir, item)
            dest_path = os.path.join(destination_dir, item)

            try:
                if os.path.isdir(src_path):
                    os.makedirs(dest_path, exist_ok=True)

                    for root, dirs, files in os.walk(src_path):
                        rel_dir = os.path.relpath(root, src_path)
                        dest_root = os.path.join(dest_path, rel_dir) if rel_dir != "." else dest_path

                        for dir_name in dirs:
                            os.makedirs(os.path.join(dest_root, dir_name), exist_ok=True)

                        for file_name in files:
                            # Artwork is never staged (it's placed straight to the real
                            # destination), so any artwork in tmp/ is residue — don't spread it.
                            if is_artwork_file(file_name):
                                skipped_artwork += 1
                                continue
                            src_file = os.path.join(root, file_name)
                            dest_file = os.path.join(dest_root, file_name)

                            if os.path.exists(dest_file) and (os.path.normpath(src_file) not in staged_now or filecmp.cmp(src_file, dest_file, shallow=False)):
                                skipped_count += 1
                                continue

                            shutil.copy2(src_file, dest_file)
                            copied_count += 1
                            copied_files.append(dest_file)
                elif os.path.isfile(src_path):
                    if is_artwork_file(item):
                        skipped_artwork += 1
                    elif os.path.exists(dest_path) and (os.path.normpath(src_path) not in staged_now or filecmp.cmp(src_path, dest_path, shallow=False)):
                        skipped_count += 1
                    else:
                        shutil.copy2(src_path, dest_path)
                        copied_count += 1
                        copied_files.append(dest_path)
            except Exception as copy_error:
                error_count += 1
                log_warning(
                    LogTags.UPLOADER,
                    f"Webhook pre-upload tmp promotion failed for item '{item}': {copy_error}",
                    title=parsed_payload.get("title"),
                    staging_dir=tmp_source_dir,
                )

        if skipped_artwork:
            log_warning(
                LogTags.UPLOADER,
                f"Skipped {skipped_artwork} artwork file(s) found in tmp/ staging — artwork is never staged, so these are residue and were not copied to the destination",
                title=parsed_payload.get("title"),
                skipped_artwork=skipped_artwork,
            )
        log_info(
            LogTags.UPLOADER,
            "Webhook pre-upload tmp promotion complete",
            title=parsed_payload.get("title"),
            copied=copied_count,
            skipped=skipped_count,
            errors=error_count,
        )
        summary["tmp_promotion"]["copied"] = copied_count
        summary["tmp_promotion"]["skipped"] = skipped_count
        summary["tmp_promotion"]["errors"] = error_count
        forget_borders(db, copied_files)

    def _run_standard_border_pass_if_enabled() -> None:
        if not run_border_pass:
            return

        tmp_source_dir = os.path.join(destination_dir, "tmp")
        if not os.path.exists(tmp_source_dir):
            log_warning(
                LogTags.UPLOADER,
                "Webhook pre-upload border pass skipped because tmp staging folder was not found",
                title=parsed_payload.get("title"),
                staging_dir=tmp_source_dir,
            )
            return

        summary["border"]["attempted"] = True
        if not auto_run_border_enabled:
            log_info(
                LogTags.UPLOADER,
                "Webhook pre-upload border pass: Auto-Run Border Replacer is off, but the Border Replacer placed the posters in the destination, so this one goes through it too",
                title=parsed_payload.get("title"),
            )

        mode_setting = get_setting(db, "border_replacer_mode")
        mode = mode_setting.value if mode_setting and mode_setting.value in {"full", "incremental"} else "incremental"

        # Load ALL border settings the same way the standalone/workflow job does, so the
        # webhook pre-upload pass follows the identical style + season config (no drift).
        from services.border_replacer import build_border_run_settings
        run_settings = build_border_run_settings(db, run_type="webhook")

        border_service = BorderReplacerService(db)
        border_result = border_service.process_posters(
            source_dir=tmp_source_dir,
            destination_dir=destination_dir,
            dry_run=dry_run,
            mode=mode,
            **run_settings,
        )

        if border_result.get("success", False):
            changed_count = int(border_result.get("changed", border_result.get("changed_count", 0)))
            skipped_count = int(border_result.get("skipped", border_result.get("skipped_count", 0)))
            summary["border"]["success"] = True
            summary["border"]["changed"] = changed_count
            summary["border"]["skipped"] = skipped_count
            log_success(
                LogTags.UPLOADER,
                "Webhook pre-upload border pass completed",
                title=parsed_payload.get("title"),
                changed=changed_count,
                skipped=skipped_count,
            )
            return

        border_error = str(border_result.get("error") or "Unknown border error").strip() or "Unknown border error"
        log_warning(
            LogTags.UPLOADER,
            f"Webhook pre-upload border pass failed ({border_error}); continuing with upload",
            title=parsed_payload.get("title"),
            error=border_error,
        )

    if rename_result.get("success", False):
        stats = rename_result.get("stats", {}) if isinstance(rename_result.get("stats", {}), dict) else {}
        summary["rename"]["success"] = True
        summary["rename"]["matched"] = int(stats.get("total_matched", 0))
        summary["rename"]["movies"] = int(stats.get("movies", 0))
        summary["rename"]["shows"] = int(stats.get("shows", 0))
        summary["rename"]["collections"] = int(stats.get("collections", 0))

        if run_border_pass:
            _run_standard_border_pass_if_enabled()
        else:
            if dry_run:
                summary["tmp_promotion"]["dry_run_skipped"] = True
                log_info(
                    LogTags.UPLOADER,
                    "Webhook pre-upload tmp promotion skipped in dry run mode",
                    title=parsed_payload.get("title"),
                )
            else:
                _promote_tmp_staging_to_destination()

        log_success(
            LogTags.UPLOADER,
            "Webhook pre-upload rename pass completed",
            title=parsed_payload.get("title"),
            matched=int(stats.get("total_matched", 0)),
            movies=int(stats.get("movies", 0)),
            series=int(stats.get("shows", 0)),
            collections=int(stats.get("collections", 0)),
        )
        return summary

    rename_error = str(rename_result.get("error") or "Unknown rename error").strip() or "Unknown rename error"
    log_warning(
        LogTags.UPLOADER,
        f"Webhook pre-upload rename pass failed ({rename_error}); continuing with direct upload attempt",
        title=parsed_payload.get("title"),
        error=rename_error,
    )
    summary["rename"]["error"] = rename_error
    return summary


def _extract_season_number_from_file_name(file_name: str) -> Optional[int]:
    base_name = Path(file_name).stem.strip().lower()
    if not base_name:
        return None

    match = re.search(r"\bseason[\s._-]*(\d{1,3})\b", base_name, re.IGNORECASE)
    if not match:
        match = re.search(r"\bs(\d{1,3})\b", base_name, re.IGNORECASE)

    if not match:
        return None

    try:
        return int(match.group(1))
    except (ValueError, IndexError):
        return None

def _is_webhook_enabled(db: Session) -> bool:
    return _read_bool_setting(db, SETTING_PLEX_WEBHOOK_ENABLED, default=True)


def _read_bool_setting(db: Session, key: str, *, default: bool = False) -> bool:
    setting = get_setting(db, key)
    if not setting or setting.value is None:
        return default
    return setting.value.strip().lower() == "true"


def _get_manual_dry_run_enabled(db: Session) -> bool:
    return _read_bool_setting(db, SETTING_ASSET_UPLOAD_MANUAL_DRY_RUN, default=True)


def _get_manual_reapply_enabled(db: Session) -> bool:
    return _read_bool_setting(db, SETTING_ASSET_UPLOAD_MANUAL_REAPPLY, default=False)


def _get_manual_remove_overlay_label_enabled(db: Session) -> bool:
    return _read_bool_setting(db, SETTING_ASSET_UPLOAD_MANUAL_REMOVE_OVERLAY_LABEL, default=False)


def _get_manual_rename_before_upload_enabled(db: Session) -> bool:
    return _read_bool_setting(db, SETTING_ASSET_UPLOAD_MANUAL_RENAME_BEFORE_UPLOAD, default=True)


def _get_manual_sync_before_upload_enabled(db: Session) -> bool:
    return _read_bool_setting(db, SETTING_ASSET_UPLOAD_MANUAL_SYNC_BEFORE_UPLOAD, default=False)


def _get_manual_border_before_upload_enabled(db: Session) -> bool:
    return _read_bool_setting(db, SETTING_ASSET_UPLOAD_MANUAL_BORDER_BEFORE_UPLOAD, default=False)


# Manual + workflow uploads share this; the webhook has its own plex_webhook_artwork.
def _get_upload_artwork_enabled(db: Session) -> bool:
    return _read_bool_setting(db, SETTING_ASSET_UPLOAD_ARTWORK, default=False)


def _get_upload_cards_enabled(db: Session) -> bool:
    return _read_bool_setting(db, SETTING_ASSET_UPLOAD_CARDS, default=False)


def _title_artwork_for_rename(db: Session, parsed_payload: Dict[str, Any]) -> Tuple[Optional[List[Dict[str, Any]]], Optional[set]]:
    """One title's logo, background and square art for the rename pass, from the artwork index,
    and the Include selection that places it. (None, None) when none of those types is selected
    or the drives hold none for the title."""
    include = get_asset_include(db)
    if not any(t in include for t in ITEM_ARTWORK_TYPES):
        return None, None
    from modules.renamer import _artwork_slot_filter
    from services.artwork_scan import indexed_artwork_boxes_for_title

    boxes = indexed_artwork_boxes_for_title(
        db, title=str(parsed_payload.get("title") or ""), tmdb_id=parsed_payload.get("tmdb_id"),
        tvdb_id=parsed_payload.get("tvdb_id"), imdb_id=parsed_payload.get("imdb_id"),
    )
    if not boxes:
        return None, None
    return boxes, _artwork_slot_filter([t for t in ARTWORK_TYPES if t in include])


def _place_webhook_cards(db: Session, service: Any, parsed_payload: Dict[str, Any]) -> int:
    """Place the imported show's episode cards from the artwork index, when the cards type is on,
    so a new episode's card is there for this job's upload. Returns how many files were written."""
    if "card" not in get_asset_include(db):
        return 0
    from services.artwork_scan import indexed_cards_for_show
    from util.data.construct import SLOT_EPISODE, slot_dest_name

    target = dict(
        title=str(parsed_payload.get("title") or ""), year=parsed_payload.get("year"), tmdb_id=parsed_payload.get("tmdb_id"),
        tvdb_id=parsed_payload.get("tvdb_id"), imdb_id=parsed_payload.get("imdb_id"),
    )
    season_number = parsed_payload.get("season_number")
    cards = indexed_cards_for_show(db, **target, season=season_number if isinstance(season_number, int) else None)
    if not cards:
        return 0
    destination = service._get_destination_dir()
    asset_folders = str(get_setting_value(db, "poster_asset_folders", "true")).lower() == "true"
    # The show's folder is where its posters or cards already are, else the folder the Arr names.
    placed = service._select_local_assets_for_target(
        [*service._get_local_assets(destination), *service._get_local_cards(destination)],
        media_type="show", season_number=None, **target,
    )
    folder_name = next((str(a["folder_name"]) for a in placed if a.get("folder_name")), None) if asset_folders else None
    if not asset_folders:
        main = next((a for a in placed if a.get("asset_type") == "main"), None)
        folder_name = Path(str(main["path"])).stem if main else None
    folder_name = folder_name or parsed_payload.get("series_folder")
    if not folder_name:
        log_debug(LogTags.UPLOADER, f"Webhook: no folder known for {target['title']} in {destination}, its episode cards wait for the Asset Renamer")
        return 0
    target_dir = Path(destination) / folder_name if asset_folders else Path(destination)
    action_type = get_setting_value(db, "poster_action_type", "copy")
    renamer = AssetRenamerService(db)
    written = 0
    for key, source in sorted(cards.items()):
        dest_file = target_dir / slot_dest_name(SLOT_EPISODE, os.path.splitext(source)[1], folder_name, asset_folders, episode=key)
        try:
            if os.path.lexists(dest_file) and os.path.exists(dest_file) and filecmp.cmp(source, dest_file):
                continue
            target_dir.mkdir(parents=True, exist_ok=True)
            if os.path.lexists(dest_file):
                os.remove(dest_file)
            renamer.process_file(source, str(dest_file), action_type)
            written += 1
        except OSError as e:
            log_warning(LogTags.UPLOADER, f"Webhook could not place the episode card {dest_file.name} for {target['title']}: {e}")
    if written:
        scope = f" season {int(season_number)}" if isinstance(season_number, int) else ""
        log_info(LogTags.UPLOADER, f"Webhook placed {written} episode card(s) for {target['title']}{scope} from the artwork drives")
    return written


def _get_manual_upload_delay_ms(db: Session) -> int:
    s = get_setting(db, SETTING_ASSET_UPLOAD_MANUAL_UPLOAD_DELAY_MS)
    try:
        return max(0, int(s.value)) if s and s.value else 50
    except (ValueError, TypeError):
        return 50


def _get_webhook_upload_delay_ms(db: Session) -> int:
    s = get_setting(db, SETTING_PLEX_WEBHOOK_UPLOAD_DELAY_MS)
    try:
        return max(0, int(s.value)) if s and s.value else 50
    except (ValueError, TypeError):
        return 50


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _is_webhook_remove_overlay_label_enabled(db: Session) -> bool:
    return _read_bool_setting(db, SETTING_PLEX_WEBHOOK_REMOVE_OVERLAY_LABEL, default=True)


def _is_webhook_artwork_enabled(db: Session) -> bool:
    return _read_bool_setting(db, SETTING_PLEX_WEBHOOK_ARTWORK, default=False)


def _is_webhook_cards_enabled(db: Session) -> bool:
    return _read_bool_setting(db, SETTING_PLEX_WEBHOOK_CARDS, default=False)


def _is_webhook_rename_then_upload_enabled(db: Session) -> bool:
    return _read_bool_setting(db, SETTING_PLEX_WEBHOOK_RENAME_THEN_UPLOAD, default=True)


def _is_webhook_adopt_existing_processed_enabled(db: Session) -> bool:
    return _read_bool_setting(db, SETTING_PLEX_WEBHOOK_ADOPT_EXISTING_PROCESSED, default=True)


def _get_webhook_retry_attempts(db: Session) -> int:
    setting = get_setting(db, SETTING_PLEX_WEBHOOK_RETRY_ATTEMPTS)
    if not setting or setting.value is None:
        return PLEX_WEBHOOK_RETRY_ATTEMPTS
    return _coerce_webhook_retry_int(
        setting.value,
        default=PLEX_WEBHOOK_RETRY_ATTEMPTS,
        minimum=1,
        maximum=PLEX_WEBHOOK_RETRY_ATTEMPTS_MAX,
    )


def _get_webhook_retry_delay_seconds(db: Session) -> int:
    setting = get_setting(db, SETTING_PLEX_WEBHOOK_RETRY_DELAY_SECONDS)
    if not setting or setting.value is None:
        return PLEX_WEBHOOK_RETRY_DELAY_SECONDS
    return _coerce_webhook_retry_int(
        setting.value,
        default=PLEX_WEBHOOK_RETRY_DELAY_SECONDS,
        minimum=1,
        maximum=PLEX_WEBHOOK_RETRY_DELAY_SECONDS_MAX,
    )


def _webhook_settle_wait_seconds(job: Any, delay_seconds: int) -> int:
    """Seconds left of the settle time, counted from when the webhook arrived, so time spent
    waiting in the queue counts toward it."""
    if delay_seconds <= 0:
        return 0
    received = getattr(job, "started_at", None)
    if received is None:
        return delay_seconds
    if received.tzinfo is None:
        received = received.replace(tzinfo=timezone.utc)
    waited = (datetime.now(timezone.utc) - received).total_seconds()
    return max(0, min(delay_seconds, int(round(delay_seconds - waited))))


def _default_webhook_stats() -> Dict[str, Any]:
    return {
        "received": 0,
        "queued": 0,
        "duplicates": 0,
        "joined": 0,
        "skipped_test": 0,
        "skipped_ignored": 0,
        "skipped_cached": 0,
        "skipped_no_asset": 0,
        "rejected_disabled": 0,
        "parse_errors": 0,
        "internal_errors": 0,
        "last_event_at": None,
        "last_queued_at": None,
        "last_error": None,
        # ?instance= tokens that matched no configured arr instance (stale after a
        # rename until the webhook URL in the arr app is updated): {token: {count,
        # source, last_seen}}. Cleared by the stats reset.
        "unknown_instance_tokens": {},
    }


def _load_webhook_stats(db: Session) -> Dict[str, Any]:
    setting = get_setting(db, SETTING_PLEX_WEBHOOK_STATS)
    if not setting or not setting.value:
        return _default_webhook_stats()
    try:
        loaded = json.loads(setting.value)
    except json.JSONDecodeError:
        loaded = {}
    if not isinstance(loaded, dict):
        loaded = {}
    defaults = _default_webhook_stats()
    defaults.update({k: v for k, v in loaded.items() if k in defaults})
    return defaults


def _load_library_configs_setting(db: Session, setting_key: str) -> list[Dict[str, Any]]:
    setting = get_setting(db, setting_key)
    if not setting or not setting.value:
        return []
    try:
        parsed = json.loads(setting.value)
    except json.JSONDecodeError:
        return []
    if not isinstance(parsed, list):
        return []
    return parsed


def _load_asset_upload_library_override(db: Session) -> Dict[str, Any]:
    setting = get_setting(db, SETTING_ASSET_UPLOAD_LIBRARY_OVERRIDE)
    if not setting or not setting.value:
        return {"enabled": False, "configs": []}
    try:
        parsed = json.loads(setting.value)
    except json.JSONDecodeError:
        parsed = {}
    if not isinstance(parsed, dict):
        parsed = {}

    enabled = bool(parsed.get("enabled", False))
    configs = parsed.get("configs", [])
    if not isinstance(configs, list):
        configs = []

    return {
        "enabled": enabled,
        "configs": configs,
    }


def _load_asset_upload_file_cache(db: Session) -> Dict[str, Dict[str, Any]]:
    from models.asset_upload import AssetUploadRecord
    records = db.query(AssetUploadRecord).all()
    return {record.file_path: record.to_dict() for record in records}


def _attach_server_labels(db: Session, entries: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Add a display-only `servers` list ("Plex 'name'", "Jellyfin 'name'") to cache
    entries, derived from the server-id prefixes of uploaded_to_library_keys via the
    media_server_id_map recorded at connect time. Unknown prefixes are skipped, so
    entries predating the map (or legacy identity-only keys) just omit the line."""
    setting = get_setting(db, "media_server_id_map")
    try:
        id_map = json.loads(setting.value) if setting and setting.value else {}
    except (ValueError, TypeError):
        id_map = {}
    if not isinstance(id_map, dict) or not id_map:
        return entries
    for entry in entries:
        labels: List[str] = []
        for key in entry.get("uploaded_to_library_keys") or []:
            prefix, _, local = str(key).partition(":")
            info = id_map.get(prefix)
            if not isinstance(info, dict):
                continue
            server = media_server_label(str(info.get("type") or ""), info.get("name"))
            # Plex cache keys carry the "/library/sections/<id>" form; titles are keyed by id
            local = local.removeprefix("/library/sections/")
            libraries = info.get("libraries") if isinstance(info.get("libraries"), dict) else {}
            title = str(libraries.get(local) or "").strip()
            label = f"{title} ({server})" if title else server
            if label not in labels:
                labels.append(label)
        entry["server_libraries"] = labels
    return entries


def _cache_summary(cache: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    entries = []
    total_library_refs = 0
    total_edition_refs = 0

    for file_path, value in cache.items():
        libraries = value.get("uploaded_to_libraries", [])
        editions = value.get("uploaded_editions", [])
        media_types = value.get("uploaded_media_types", [])
        total_library_refs += len(libraries)
        total_edition_refs += len(editions)
        entries.append(
            {
                "file_path": file_path,
                "uploaded_to_libraries": libraries,
                "uploaded_to_library_keys": value.get("uploaded_to_library_keys", []),
                "uploaded_editions": editions,
                "uploaded_media_types": media_types,
            }
        )

    return {
        "entries_count": len(entries),
        "total_library_refs": total_library_refs,
        "total_edition_refs": total_edition_refs,
        "entries": entries,
    }



def _fast_cache_summary(db: Session) -> Dict[str, Any]:
    """
    Build a cache summary using targeted SQL queries instead of loading all records.

    Returns the same shape as _cache_summary but only fetches the last 10 entries
    for the recent-entries display widget.  Aggregate counts use SQL so the event
    loop is not held up iterating thousands of ORM objects.
    """
    from models.asset_upload import AssetUploadRecord

    entries_count = db.query(func.count()).select_from(AssetUploadRecord).scalar() or 0

    total_library_refs = (
        db.query(
            func.coalesce(
                func.sum(func.json_array_length(AssetUploadRecord.uploaded_to_libraries)),
                0,
            )
        ).scalar()
        or 0
    )

    total_edition_refs = (
        db.query(
            func.coalesce(
                func.sum(func.json_array_length(AssetUploadRecord.uploaded_editions)),
                0,
            )
        ).scalar()
        or 0
    )

    recent_records_desc = (
        db.query(AssetUploadRecord)
        .order_by(AssetUploadRecord.id.desc())
        .limit(10)
        .all()
    )
    # Reverse back to ascending order so the frontend's .slice(-10).reverse() works correctly
    recent_records = list(reversed(recent_records_desc))

    entries = _attach_server_labels(
        db,
        [
            {
                "file_path": record.file_path,
                **record.to_dict(),
            }
            for record in recent_records
        ],
    )

    return {
        "entries_count": entries_count,
        "total_library_refs": int(total_library_refs),
        "total_edition_refs": int(total_edition_refs),
        "entries": entries,
    }


def _export_title_from_file_path(file_path: str) -> str:
    path = file_path.strip().rstrip("/")
    if not path:
        return "Unknown"

    parts = [part for part in path.split("/") if part]
    if not parts:
        return "Unknown"

    filename = parts[-1].lower()
    if filename.startswith("season") and len(parts) >= 2:
        return parts[-2]
    if filename == "poster.jpg" and len(parts) >= 2:
        return parts[-2]

    stem = parts[-1]
    if "." in stem:
        stem = stem.rsplit(".", 1)[0]
    return stem


def _export_season_number_from_file_path(file_path: str) -> Optional[int]:
    path = file_path.strip().rstrip("/")
    if not path:
        return None

    parts = [part for part in path.split("/") if part]
    if not parts:
        return None

    filename = parts[-1].lower()
    if not filename.startswith("season"):
        return None

    digits = "".join(ch for ch in filename if ch.isdigit())
    if not digits:
        return None
    try:
        return int(digits)
    except ValueError:
        return None


def _classify_cache_media_type(file_path: str, value: Dict[str, Any]) -> str:
    lowered = file_path.lower()
    if "/season" in lowered:
        return "seasons"

    media_types = value.get("uploaded_media_types", [])
    if isinstance(media_types, list):
        normalized_media_types = {
            str(media_type).strip().lower()
            for media_type in media_types
            if isinstance(media_type, str) and media_type.strip()
        }
        if "collections" in normalized_media_types:
            return "collections"
        if "movies" in normalized_media_types:
            return "movies"
        if "seasons" in normalized_media_types:
            return "seasons"
        if "shows" in normalized_media_types:
            return "shows"

    editions = value.get("uploaded_editions", [])
    if isinstance(editions, list) and any(isinstance(edition, str) and edition.strip() for edition in editions):
        return "movies"

    if "{tvdb-" in lowered:
        return "shows"

    return "collections"


def _build_cache_grouped_by_library(cache: Dict[str, Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    grouped: Dict[str, Dict[str, Any]] = {}

    for file_path, value in cache.items():
        libraries = value.get("uploaded_to_libraries", [])
        editions = value.get("uploaded_editions", [])
        if not isinstance(libraries, list):
            libraries = []
        if not isinstance(editions, list):
            editions = []

        media_type = _classify_cache_media_type(file_path, value)
        title = _export_title_from_file_path(file_path)
        season_number = _export_season_number_from_file_path(file_path)
        entry = {
            "title": title,
            "file_path": file_path,
            "uploaded_editions": editions,
            "uploaded_media_types": value.get("uploaded_media_types", []),
            "season_number": season_number,
        }

        for library in libraries:
            if not isinstance(library, str) or not library.strip():
                continue
            library_name = library.strip()
            if library_name not in grouped:
                grouped[library_name] = {
                    "collections": [],
                    "movies": [],
                    "shows_by_title": {},
                }
            if media_type == "collections":
                grouped[library_name]["collections"].append(entry)
            elif media_type == "movies":
                grouped[library_name]["movies"].append(entry)
            elif media_type in {"shows", "seasons"}:
                shows_by_title = grouped[library_name]["shows_by_title"]
                show_group = shows_by_title.get(title)
                if not isinstance(show_group, dict):
                    show_group = {
                        "title": title,
                        "show_posters": [],
                        "seasons": [],
                    }
                    shows_by_title[title] = show_group

                if media_type == "shows":
                    show_group["show_posters"].append(entry)
                else:
                    show_group["seasons"].append(entry)

    sorted_grouped: Dict[str, Dict[str, Any]] = {}
    for library_name in sorted(grouped):
        library_groups = grouped[library_name]
        sorted_collections = sorted(library_groups["collections"], key=lambda item: item["title"].lower())
        sorted_movies = sorted(library_groups["movies"], key=lambda item: item["title"].lower())
        shows_by_title = library_groups.get("shows_by_title", {})
        sorted_shows = []
        for show_title in sorted(shows_by_title):
            show_group = shows_by_title[show_title]
            show_posters = sorted(show_group.get("show_posters", []), key=lambda item: item["file_path"].lower())
            seasons = sorted(
                show_group.get("seasons", []),
                key=lambda item: (
                    int(item.get("season_number") or 0),
                    item.get("file_path", "").lower(),
                ),
            )
            sorted_shows.append(
                {
                    "title": show_title,
                    "show_posters": show_posters,
                    "seasons": seasons,
                    "counts": {
                        "show_posters": len(show_posters),
                        "seasons": len(seasons),
                    },
                }
            )

        shows_total = sum(group["counts"]["show_posters"] for group in sorted_shows)
        seasons_total = sum(group["counts"]["seasons"] for group in sorted_shows)
        sorted_grouped[library_name] = {
            "totals": {
                "collections": len(sorted_collections),
                "movies": len(sorted_movies),
                "shows": shows_total,
                "seasons": seasons_total,
            },
            "collections": sorted_collections,
            "movies": sorted_movies,
            "shows": sorted_shows,
        }

    return sorted_grouped


def _build_library_totals(grouped_by_library: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    per_library: Dict[str, Dict[str, int]] = {}
    totals = {
        "libraries": 0,
        "collections": 0,
        "movies": 0,
        "shows": 0,
        "seasons": 0,
    }

    for library_name, grouped in grouped_by_library.items():
        grouped_totals = grouped.get("totals", {}) if isinstance(grouped, dict) else {}
        collections_count = int(grouped_totals.get("collections", 0)) if isinstance(grouped_totals, dict) else 0
        movies_count = int(grouped_totals.get("movies", 0)) if isinstance(grouped_totals, dict) else 0
        shows_count = int(grouped_totals.get("shows", 0)) if isinstance(grouped_totals, dict) else 0
        seasons_count = int(grouped_totals.get("seasons", 0)) if isinstance(grouped_totals, dict) else 0

        per_library[library_name] = {
            "collections": collections_count,
            "movies": movies_count,
            "shows": shows_count,
            "seasons": seasons_count,
        }

        totals["libraries"] += 1
        totals["collections"] += collections_count
        totals["movies"] += movies_count
        totals["shows"] += shows_count
        totals["seasons"] += seasons_count

    return {
        "totals": totals,
        "per_library": per_library,
    }


def _build_cache_export_payload(cache: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    grouped_by_library = _build_cache_grouped_by_library(cache)
    return {
        "exported_at": _utc_now_iso(),
        "entries_count": len(cache),
        "library_totals": _build_library_totals(grouped_by_library),
        "grouped_by_library": grouped_by_library,
    }


def _build_cache_clear_response(
    cache: Dict[str, Dict[str, Any]],
    *,
    removed: int,
    cleared_file_path: Optional[str],
) -> Dict[str, Any]:
    summary = _cache_summary(cache)
    summary.update(
        {
            "success": True,
            "removed": removed,
            "cleared_file_path": cleared_file_path,
        }
    )
    return summary


def _save_webhook_stats(db: Session, stats: Dict[str, Any], *, commit: bool = True) -> None:
    upsert_setting(db, SETTING_PLEX_WEBHOOK_STATS, json.dumps(stats))
    if commit:
        db.commit()


def _increment_webhook_stat(db: Session, *keys: str, last_error: Optional[str] = None, queued: bool = False, commit: bool = True) -> None:
    # Multiple keys batch into one stats write; commit=False defers to the caller's
    # commit so a webhook event costs one write transaction, not several.
    stats = _load_webhook_stats(db)
    for key in keys:
        if key in stats and isinstance(stats[key], int):
            stats[key] += 1
    stats["last_event_at"] = _utc_now_iso()
    if queued:
        stats["last_queued_at"] = stats["last_event_at"]
    if last_error:
        stats["last_error"] = last_error
    _save_webhook_stats(db, stats, commit=commit)


def _reset_webhook_stats(db: Session) -> Dict[str, Any]:
    stats = _default_webhook_stats()
    _save_webhook_stats(db, stats)
    return stats


_UNKNOWN_INSTANCE_TOKEN_CAP = 10


def _record_unknown_instance_token(db: Session, token: str, source: str) -> None:
    """Track a webhook ?instance= token that matched no configured arr instance so the
    Asset Upload page can warn that a webhook URL is stale (typically after a rename)."""
    stats = _load_webhook_stats(db)
    tokens = stats.get("unknown_instance_tokens")
    if not isinstance(tokens, dict):
        tokens = {}
    entry = tokens.get(token)
    if not isinstance(entry, dict):
        entry = {}
    tokens[token] = {
        "count": int(entry.get("count", 0) or 0) + 1,
        "source": source or str(entry.get("source", "")),
        "last_seen": _utc_now_iso(),
    }
    if len(tokens) > _UNKNOWN_INSTANCE_TOKEN_CAP:
        # Garbage tokens shouldn't grow the blob forever; keep the most recently seen.
        ordered = sorted(tokens.items(), key=lambda kv: str(kv[1].get("last_seen", "")))
        tokens = dict(ordered[-_UNKNOWN_INSTANCE_TOKEN_CAP:])
    stats["unknown_instance_tokens"] = tokens
    _save_webhook_stats(db, stats)


def _to_int(value: Any) -> Optional[int]:
    try:
        if value is None:
            return None
        return int(value)
    except (TypeError, ValueError):
        return None


# Arr events that never mean new media landed: renames, grabs, health and deletes.
# Anything else (Download, ImportComplete, adds, unknown custom payloads) still queues.
_ARR_IGNORED_EVENTS = {
    "grab", "rename", "health", "healthrestored", "applicationupdate", "manualinteractionrequired",
    "seriesdelete", "moviedelete", "episodefiledelete", "moviefiledelete",
}


def _arr_file_paths(files: Any) -> list[str]:
    """Paths of the file entries an Arr webhook lists (episodeFile, episodeFiles, deletedFiles)."""
    entries = files if isinstance(files, list) else [files]
    paths = [str(entry.get("path") or entry.get("relativePath") or "").strip() for entry in entries if isinstance(entry, dict)]
    return [path for path in paths if path]


def _arr_episode_numbers(episodes: Any) -> list[list[int]]:
    """The [season, episode] pairs an import names."""
    pairs: list[list[int]] = []
    for episode in episodes if isinstance(episodes, list) else []:
        if isinstance(episode, dict):
            season, number = _to_int(episode.get("seasonNumber")), _to_int(episode.get("episodeNumber"))
            if season is not None and number is not None:
                pairs.append([season, number])
    return pairs


def _file_episode_numbers(season: Any, first: Any, last: Any = None) -> list[list[int]]:
    """The [season, episode] pairs of one file; a file of two episodes names both."""
    season, first = _to_int(season), _to_int(first)
    if season is None or first is None:
        return []
    last = min(_to_int(last) or first, first + 20)  # a file holds a few episodes at most
    return [[season, number] for number in range(first, max(first, last) + 1)]


def _quoted_file_names(paths: list) -> str:
    """'a.mkv', 'b.mkv' and 3 more: the names of a few files, without their folders."""
    names = [re.split(r"[\\/]", str(path))[-1] for path in paths if path]
    shown = ", ".join(repr(name) for name in names[:3])
    return f"{shown} and {len(names) - 3} more" if len(names) > 3 else shown


def _parse_arr_webhook_payload(payload: Dict[str, Any]) -> Dict[str, Any]:
    raw_event = str(payload.get("eventType") or payload.get("event") or "unknown").strip()
    event_type = raw_event.lower()

    # Instance nams and url fallback
    instance_name = str(payload.get("instanceName") or "").strip() or None
    application_url = str(payload.get("applicationUrl") or "").strip() or None

    if event_type == "test":
        return {
            "skip": True,
            "reason": "ARR test webhook received",
            "event_type": event_type,
        }

    if event_type in _ARR_IGNORED_EVENTS:
        app = "Radarr" if isinstance(payload.get("movie"), dict) else "Sonarr"
        subject = payload.get("movie") if app == "Radarr" else payload.get("series")
        title = str(subject.get("title") or "").strip() if isinstance(subject, dict) else ""
        return {
            "skip": True,
            "stat": "skipped_ignored",
            "reason": f"Ignored {app} event '{raw_event}'" + (f" for {title}" if title else ""),
            "event_type": event_type,
            "source": app.lower(),
        }

    if isinstance(payload.get("movie"), dict):
        movie = payload["movie"]
        title = str(movie.get("title") or payload.get("movieTitle") or "").strip()
        year = _to_int(movie.get("year") or payload.get("movieYear"))
        if not title:
            raise ValueError("Missing movie title in webhook payload")

        movie_file = payload.get("movieFile") or {}
        movie_file_path = str(movie_file.get("path") or movie_file.get("relativePath") or "").strip()
        replaced_files = [
            str(old.get("path") or old.get("relativePath") or "").strip()
            for old in (payload.get("deletedFiles") or []) if isinstance(old, dict)
        ]

        return {
            "event_type": event_type,
            "media_type": "movie",
            "title": title,
            "year": year,
            "season_number": None,
            "source": "radarr",
            "tmdb_id": _to_int(movie.get("tmdbId") or payload.get("tmdbId")),
            "imdb_id": str(movie.get("imdbId") or payload.get("imdbId") or "").strip() or None,
            "tvdb_id": None,
            "is_upgrade": bool(payload.get("isUpgrade", False)),
            "movie_file_path": movie_file_path,
            "replaced_movie_files": [path for path in replaced_files if path],
            "instance_name": instance_name,
            "application_url": application_url,
        }

    if isinstance(payload.get("series"), dict):
        series = payload["series"]
        title = str(series.get("title") or payload.get("seriesTitle") or "").strip()
        year = _to_int(series.get("year"))
        if not title:
            raise ValueError("Missing series title in webhook payload")

        season_number = _to_int(payload.get("seasonNumber"))
        episodes = payload.get("episodes")
        if season_number is None and isinstance(episodes, list) and episodes:
            first_episode = episodes[0]
            if isinstance(first_episode, dict):
                season_number = _to_int(first_episode.get("seasonNumber"))

        return {
            "event_type": event_type,
            "media_type": "show",
            "title": title,
            "year": year,
            "season_number": season_number,
            "source": "sonarr",
            "tmdb_id": None,
            "imdb_id": str(series.get("imdbId") or payload.get("imdbId") or "").strip() or None,
            "tvdb_id": _to_int(series.get("tvdbId") or payload.get("tvdbId")),
            "is_upgrade": bool(payload.get("isUpgrade", False)),
            # One file per import event, or every file of a finished download
            "episode_files": _arr_file_paths(payload.get("episodeFile") or payload.get("episodeFiles")),
            "imported_episodes": _arr_episode_numbers(episodes),
            "replaced_episode_files": _arr_file_paths(payload.get("deletedFiles")),
            "series_folder": os.path.basename(str(series.get("path") or "").replace("\\", "/").rstrip("/")) or None,
            "instance_name": instance_name,
            "application_url": application_url,
        }

    raise ValueError("Unsupported webhook payload: expected Radarr movie or Sonarr series object")


def _parse_plex_webhook_payload(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Parse a Plex webhook payload (the JSON from the multipart ``payload`` field).

    Only ``library.new`` queues work; every other event (media.play etc. — users often
    enable them all) is skipped. Season/episode adds resolve to their show so a batch
    of episode webhooks collapses to one targeted run via the dedupe cache.
    """
    event_type = str(payload.get("event") or "unknown").strip().lower()
    if event_type != "library.new":
        return {
            "skip": True,
            "reason": f"Ignored Plex event '{event_type}'",
            "event_type": event_type,
        }

    metadata = payload.get("Metadata")
    if not isinstance(metadata, dict):
        raise ValueError("Unsupported Plex webhook payload: missing Metadata object")

    server = payload.get("Server") if isinstance(payload.get("Server"), dict) else {}
    item_type = str(metadata.get("type") or "").strip().lower()
    imported: list[list[int]] = []

    if item_type == "movie":
        media_type = "movie"
        rating_key = metadata.get("ratingKey")
        title = str(metadata.get("title") or "").strip()
        year = _to_int(metadata.get("year"))
        season_number = None
    elif item_type == "show":
        media_type = "show"
        rating_key = metadata.get("ratingKey")
        title = str(metadata.get("title") or "").strip()
        year = _to_int(metadata.get("year"))
        season_number = None
    elif item_type == "season":
        media_type = "show"
        rating_key = metadata.get("parentRatingKey")
        title = str(metadata.get("parentTitle") or "").strip()
        year = None
        season_number = _to_int(metadata.get("index"))
    elif item_type == "episode":
        media_type = "show"
        rating_key = metadata.get("grandparentRatingKey")
        title = str(metadata.get("grandparentTitle") or "").strip()
        year = None
        season_number = _to_int(metadata.get("parentIndex"))
        imported = _file_episode_numbers(season_number, metadata.get("index"))
    else:
        return {
            "skip": True,
            "reason": f"Ignored Plex item type '{item_type or 'unknown'}'",
            "event_type": event_type,
        }

    if not title:
        raise ValueError("Missing title in Plex webhook payload")
    rating_key = str(rating_key or "").strip()
    if not rating_key:
        raise ValueError("Missing ratingKey in Plex webhook payload")

    return {
        "event_type": event_type,
        "media_type": media_type,
        "title": title,
        "year": year,
        "season_number": season_number,
        "source": "plex",
        "tmdb_id": None,
        "imdb_id": None,
        "tvdb_id": None,
        "imported_episodes": imported,
        "plex_rating_key": rating_key,
        "plex_server_uuid": str(server.get("uuid") or "").strip() or None,
        "instance_name": str(server.get("title") or "").strip() or None,
        "application_url": None,
    }


def _resolve_plex_webhook_ids(db: Session, parsed_payload: Dict[str, Any]) -> Optional[str]:
    """Fill external ids on a Plex-sourced webhook payload by fetching the item from the
    originating server (Plex webhooks carry only plex:// guids). Returns an error string
    when the item can't be found on any configured Plex server."""
    from util.media_server import create_media_server_client
    from util.media_server.instances import is_plex_instance

    rating_key = str(parsed_payload.get("plex_rating_key") or "")
    server_uuid = str(parsed_payload.get("plex_server_uuid") or "")

    instances_setting = get_setting(db, "plex_instances")
    try:
        instances = json.loads(instances_setting.value) if instances_setting and instances_setting.value else []
    except json.JSONDecodeError:
        instances = []

    candidates = [i for i in instances if isinstance(i, dict) and is_plex_instance(i)]
    if not candidates:
        return "No Plex instances configured to resolve the webhook item against"

    uuid_matched_any = False
    for instance in candidates:
        try:
            client = create_media_server_client(instance)
            if client is None:
                continue
            if server_uuid:
                info = client.get_server_info()
                if info and info.server_id and info.server_id != server_uuid:
                    continue
            uuid_matched_any = True
            if client.item_is_loading(rating_key):
                # Fetching it now would leave it without ids in Plex; a retry reads them once it is loaded
                parsed_payload["_plex_ids_pending"] = True
                log_info(
                    LogTags.UPLOADER,
                    f"Plex '{instance.get('name')}' is still loading the details of {parsed_payload.get('title')}; "
                    "its ids are read once that finishes",
                    title=parsed_payload.get("title"),
                    rating_key=rating_key,
                )
                return None
            item = client.get_item(rating_key)
            if item is None:
                continue
            ids = item.provider_ids or {}
            tmdb = str(ids.get("tmdb") or "").strip()
            tvdb = str(ids.get("tvdb") or "").strip()
            if parsed_payload.get("media_type") == "movie":
                parsed_payload["tmdb_id"] = int(tmdb) if tmdb.isdigit() else None
            else:
                # Series stay keyed on tvdb, same as Sonarr payloads
                parsed_payload["tvdb_id"] = int(tvdb) if tvdb.isdigit() else None
            parsed_payload["imdb_id"] = str(ids.get("imdb") or "").strip() or None
            if parsed_payload.get("year") is None:
                parsed_payload["year"] = item.year
            log_info(
                LogTags.UPLOADER,
                f"Plex webhook item resolved on '{instance.get('name')}': "
                f"tmdb={parsed_payload.get('tmdb_id')} tvdb={parsed_payload.get('tvdb_id')} imdb={parsed_payload.get('imdb_id')}",
                title=parsed_payload.get("title"),
                rating_key=rating_key,
            )
            return None
        except Exception as exc:
            log_warning(
                LogTags.UPLOADER,
                f"Plex webhook id resolution failed on '{instance.get('name')}': {exc}",
            )

    if server_uuid and not uuid_matched_any:
        # Account-level Plex webhooks fire from every server the account owns;
        # an event from a server not configured here is benign, not an error
        parsed_payload["_unconfigured_server"] = True
        return None

    return f"Webhook item (ratingKey {rating_key}) was not found on any configured Plex server"


def _parse_jellyfin_webhook_payload(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Parse a Jellyfin Webhook-plugin payload (Generic destination, Item Added).

    Works with "Send All Properties" or a template using the plugin's canonical key
    names. Only ItemAdded queues work; other notification types are skipped. Season
    and episode adds resolve to their series so a batch of episode webhooks collapses
    to one targeted run via the dedupe cache.
    """
    event_type = str(payload.get("NotificationType") or "unknown").strip()
    if event_type.lower() != "itemadded":
        return {
            "skip": True,
            "reason": f"Ignored Jellyfin event '{event_type}'",
            "event_type": event_type,
        }

    item_type = str(payload.get("ItemType") or "").strip().lower()
    item_id = str(payload.get("ItemId") or "").strip()
    series_id = str(payload.get("SeriesId") or "").strip()
    imported: list[list[int]] = []

    if item_type == "movie":
        media_type = "movie"
        rating_key = item_id
        title = str(payload.get("Name") or "").strip()
        year = _to_int(payload.get("Year"))
        season_number = None
    elif item_type == "series":
        media_type = "show"
        rating_key = item_id
        title = str(payload.get("Name") or "").strip()
        year = _to_int(payload.get("Year"))
        season_number = None
    elif item_type in SHOW_PART_TYPES:
        media_type = "show"
        # SeriesId when the template carries it; otherwise the item's own id and the
        # resolver walks up to the series
        rating_key = series_id or item_id
        title = str(payload.get("SeriesName") or "").strip()
        year = None
        season_number = _to_int(payload.get("SeasonNumber"))
        if item_type == "episode":
            imported = _file_episode_numbers(season_number, payload.get("EpisodeNumber"), payload.get("EpisodeNumberEnd"))
    else:
        return {
            "skip": True,
            "reason": f"Ignored Jellyfin item type '{item_type or 'unknown'}'",
            "event_type": event_type,
        }

    if not title:
        raise ValueError("Missing title in Jellyfin webhook payload")
    if not rating_key:
        raise ValueError("Missing ItemId in Jellyfin webhook payload")

    # Movie/series payloads carry their own provider ids. Season/episode payloads
    # carry the SEASON'S/EPISODE'S ids (different namespaces) — never use those for
    # series matching; the resolver fetches the series' ids instead.
    def pid(key: str) -> str:
        return str(payload.get(key) or "").strip()

    tmdb_id: Optional[int] = None
    tvdb_id: Optional[int] = None
    imdb_id: Optional[str] = None
    if item_type == "movie":
        tmdb_id = _to_int(pid("Provider_tmdb"))
        imdb_id = pid("Provider_imdb") or None
    elif item_type == "series":
        tvdb_id = _to_int(pid("Provider_tvdb"))
        imdb_id = pid("Provider_imdb") or None

    return {
        "event_type": "itemadded",
        "media_type": media_type,
        "title": title,
        "year": year,
        "season_number": season_number,
        "source": "jellyfin",
        "tmdb_id": tmdb_id,
        "imdb_id": imdb_id,
        "tvdb_id": tvdb_id,
        "imported_episodes": imported,
        "plex_rating_key": rating_key,
        "plex_server_uuid": str(payload.get("ServerId") or "").strip() or None,
        "jellyfin_item_id": item_id or None,
        "instance_name": str(payload.get("ServerName") or "").strip() or None,
        "application_url": None,
    }


def _tofa_episode_numbers(episodes: Any) -> list[list[int]]:
    """The [season, episode] pairs a Tofa message names; a file of two episodes names both."""
    pairs: list[list[int]] = []
    for episode in episodes if isinstance(episodes, list) else []:
        if not isinstance(episode, dict):
            continue
        for pair in _file_episode_numbers(episode.get("season"), episode.get("episode"), episode.get("episode_end")):
            if pair not in pairs:
                pairs.append(pair)
    return pairs


def _parse_tofa_webhook_payload(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Parse a Tofa notification sent to an "Any URL" destination.

    Only "New movies" and "New episodes" for one title queue work. A test or sample message,
    a library import (it names no title), a digest and every other event are skipped. Tofa
    groups a show's new files into one message, so all its episodes are named here.
    """
    event_type = str(payload.get("event") or "unknown").strip().lower()
    data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    server = payload.get("server") if isinstance(payload.get("server"), dict) else {}

    def skipped(reason: str, stat: str = "skipped_ignored") -> Dict[str, Any]:
        return {"skip": True, "stat": stat, "reason": reason, "event_type": event_type, "source": "tofa"}

    if event_type == "test" or data.get("sample"):
        return skipped("Tofa test message received", "skipped_test")
    if event_type not in ("movie.imported", "episode.imported"):
        return skipped(f"Ignored Tofa event '{event_type}'")
    if data.get("bulk"):
        return skipped("Ignored a Tofa library import: it names no title")
    if payload.get("digest") or data.get("digest"):
        return skipped("Ignored a Tofa digest: set the destination to send as it happens")

    title = str(data.get("title") or "").strip()
    media_id = str(data.get("media_id") or "").strip()
    if not title:
        raise ValueError("Missing title in Tofa webhook payload: leave the destination's JSON body empty")
    if not media_id:
        raise ValueError("Missing media_id in Tofa webhook payload")

    movie = event_type == "movie.imported"
    imported = [] if movie else _tofa_episode_numbers(data.get("episodes"))
    seasons = {season for season, _ in imported}
    return {
        "event_type": event_type,
        "media_type": "movie" if movie else "show",
        "title": title,
        "year": _to_int(data.get("year")),
        # Episodes of one season target that season, of several the whole show
        "season_number": next(iter(seasons)) if len(seasons) == 1 else None,
        "source": "tofa",
        # A show's TMDB id stays out: series are keyed on tvdb, read from the server
        "tmdb_id": _to_int(data.get("tmdb_id")) if movie else None,
        "imdb_id": None,
        "tvdb_id": None,
        "imported_episodes": imported,
        "plex_rating_key": media_id,
        "plex_server_uuid": str(server.get("id") or "").strip() or None,
        "instance_name": str(server.get("name") or "").strip() or None,
        "application_url": None,
    }


def _resolve_jellyfin_webhook_ids(db: Session, parsed_payload: Dict[str, Any]) -> Optional[str]:
    """Fill external ids on a Jellyfin-sourced webhook payload when the payload didn't
    carry usable ones (season/episode adds, or movies the server hasn't identified).
    Returns an error string when the item can't be found on any configured Jellyfin
    server."""
    from util.media_server.instances import is_jellyfin_instance

    return _resolve_server_webhook_ids(db, parsed_payload, "Jellyfin", is_jellyfin_instance)


def _resolve_tofa_webhook_ids(db: Session, parsed_payload: Dict[str, Any]) -> Optional[str]:
    """Fill external ids on a Tofa-sourced webhook payload from the title on the server: a
    show's message carries its TMDB id only, and series are keyed on tvdb. Returns an error
    string when the title can't be found on any configured Tofa server."""
    from util.media_server.instances import is_tofa_instance

    return _resolve_server_webhook_ids(db, parsed_payload, "Tofa", is_tofa_instance)


def _resolve_server_webhook_ids(
    db: Session, parsed_payload: Dict[str, Any], server: str, is_kind: Callable[[Dict[str, Any]], bool],
) -> Optional[str]:
    """The item a Jellyfin or Tofa webhook names, read from the configured server it came from."""
    if parsed_payload.get("tmdb_id") or parsed_payload.get("tvdb_id") or parsed_payload.get("imdb_id"):
        return None

    from util.media_server import create_media_server_client

    rating_key = str(parsed_payload.get("plex_rating_key") or "")
    server_id = str(parsed_payload.get("plex_server_uuid") or "")

    instances_setting = get_setting(db, "plex_instances")
    try:
        instances = json.loads(instances_setting.value) if instances_setting and instances_setting.value else []
    except json.JSONDecodeError:
        instances = []

    candidates = [i for i in instances if isinstance(i, dict) and is_kind(i)]
    if not candidates:
        return f"No {server} instances configured to resolve the webhook item against"

    uuid_matched_any = False
    for instance in candidates:
        try:
            client = create_media_server_client(instance)
            if client is None:
                continue
            if server_id and client.server_id and client.server_id != server_id:
                continue
            uuid_matched_any = True
            item = client.get_item(rating_key)
            # Season/episode keys walk up to the series (episodes carry SeriesId directly)
            hops = 0
            while item is not None and item.item_type in SHOW_PART_TYPES and item.parent_id and hops < 2:
                item = client.get_item(item.parent_id)
                hops += 1
            if item is None:
                continue
            ids = item.provider_ids or {}
            tmdb = str(ids.get("tmdb") or "").strip()
            tvdb = str(ids.get("tvdb") or "").strip()
            if parsed_payload.get("media_type") == "movie":
                parsed_payload["tmdb_id"] = int(tmdb) if tmdb.isdigit() else None
            else:
                # Series stay keyed on tvdb, same as Sonarr payloads
                parsed_payload["tvdb_id"] = int(tvdb) if tvdb.isdigit() else None
            parsed_payload["imdb_id"] = str(ids.get("imdb") or "").strip() or None
            if parsed_payload.get("year") is None:
                parsed_payload["year"] = item.year
            if item.item_id:
                parsed_payload["plex_rating_key"] = str(item.item_id)
            log_info(
                LogTags.UPLOADER,
                f"{server} webhook item resolved on '{instance.get('name')}': "
                f"tmdb={parsed_payload.get('tmdb_id')} tvdb={parsed_payload.get('tvdb_id')} imdb={parsed_payload.get('imdb_id')}",
                title=parsed_payload.get("title"),
                rating_key=rating_key,
            )
            return None
        except Exception as exc:
            log_warning(
                LogTags.UPLOADER,
                f"{server} webhook id resolution failed on '{instance.get('name')}': {exc}",
            )

    if server_id and not uuid_matched_any:
        # Event from a server not configured here — benign, not an error
        parsed_payload["_unconfigured_server"] = True
        return None

    return f"Webhook item (id {rating_key}) was not found on any configured {server} server"


def _load_webhook_dedupe_cache(db: Session) -> Dict[str, Any]:
    cache_setting = get_setting(db, SETTING_PLEX_WEBHOOK_DEDUPE_CACHE)
    try:
        cache = json.loads(cache_setting.value) if cache_setting and cache_setting.value else {}
    except json.JSONDecodeError:
        cache = {}

    if not isinstance(cache, dict):
        return {}

    return cache


def _normalize_dedupe_entry(value: Any) -> Optional[Dict[str, Any]]:
    """Coerce a stored dedupe-cache value into the structured record shape.

    The cache is ``{ identity_string: record }`` where ``record`` carries the event
    fields plus a ``ts`` timestamp. Entries written by older builds stored a bare
    integer timestamp keyed by a delimited string; those are kept only for pruning
    (``legacy=True``) and ignored by field-based search/clear filters — they age out
    within the dedupe window after an upgrade.
    """
    if isinstance(value, dict) and isinstance(value.get("ts"), int):
        return value
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return {"ts": value, "legacy": True}
    return None


def _prune_webhook_dedupe_cache(cache: Dict[str, Any], cutoff_ts: int) -> Dict[str, Dict[str, Any]]:
    pruned: Dict[str, Dict[str, Any]] = {}
    for key, value in cache.items():
        entry = _normalize_dedupe_entry(value)
        if entry is None:
            continue
        if int(entry.get("ts", 0)) >= cutoff_ts:
            pruned[key] = entry
    return pruned


def _load_pruned_webhook_dedupe_cache(db: Session, cutoff_ts: int) -> Dict[str, Dict[str, Any]]:
    cache = _load_webhook_dedupe_cache(db)
    return _prune_webhook_dedupe_cache(cache, cutoff_ts)


def _media_id_token(parsed_payload: Dict[str, Any]) -> Optional[str]:
    """Return a canonical external-ID token for dedupe identity, or None.

    Prefers tmdb, then tvdb, then imdb — whichever the ARR payload supplies. When an
    ID is present it makes the identity collision-proof; when absent the identity
    falls back to normalized title+year.
    """
    tmdb_id = parsed_payload.get("tmdb_id")
    tvdb_id = parsed_payload.get("tvdb_id")
    imdb_id = parsed_payload.get("imdb_id")
    if isinstance(tmdb_id, int):
        return f"tmdb-{tmdb_id}"
    if isinstance(tvdb_id, int):
        return f"tvdb-{tvdb_id}"
    if isinstance(imdb_id, str) and imdb_id.strip():
        return f"imdb-{imdb_id.strip()}"
    rating_key = parsed_payload.get("plex_rating_key")
    if rating_key:
        # Plex payloads carry no external ids; the server-scoped rating key is just as unique
        return f"plexkey-{parsed_payload.get('plex_server_uuid') or '_'}-{rating_key}"
    return None


def _webhook_dedupe_record(parsed_payload: Dict[str, Any]) -> Dict[str, Any]:
    """Build the structured dedupe record for a parsed webhook payload (no ``ts``)."""
    year = parsed_payload.get("year")
    season = parsed_payload.get("season_number")
    return {
        "instance": parsed_payload.get("arr_instance") or None,
        "source": parsed_payload.get("source", "unknown"),
        "event": parsed_payload.get("event_type", "unknown"),
        "media": parsed_payload.get("media_type", "unknown"),
        "id": _media_id_token(parsed_payload),
        "title": normalize_titles(parsed_payload.get("title", "")),
        "year": year if isinstance(year, int) else None,
        "season": season if isinstance(season, int) else None,
        # The movie file Radarr imported: a second import under another file is a new event
        "file": re.split(r"[\\/]", str(parsed_payload.get("movie_file_path") or "").strip())[-1].strip().lower() or None,
    }


def _webhook_dedupe_identity(record: Dict[str, Any]) -> str:
    """Compute the opaque dedupe identity for a structured record.

    When a media ID is present it is authoritative (so the same item dedupes even if
    its title string varies between events, and two different items sharing a
    title+year never collide). Without an ID, identity falls back to title+year.
    The ``id``/``tt`` discriminator prevents a title from masquerading as an ID token.
    """
    parts = [
        _dedupe_instance_token(record.get("instance")),
        str(record.get("source") or ""),
        str(record.get("event") or ""),
        str(record.get("media") or ""),
    ]
    media_id = record.get("id")
    if media_id:
        parts += ["id", str(media_id)]
    else:
        parts += [
            "tt",
            str(record.get("title") or ""),
            str(record.get("year") if record.get("year") is not None else ""),
        ]
    parts.append(str(record.get("season") if record.get("season") is not None else ""))
    if record.get("file"):
        parts.append(str(record["file"]).replace("|", " "))
    return "|".join(parts)


def _dedupe_instance_token(arr_instance: Optional[str]) -> str:
    """Normalize a resolved Arr instance name into a delimiter-safe identity token.

    ``|`` (and ``:`` for legacy safety) are identity delimiters, so they are stripped
    from the instance name. Unmapped/unidentified events collapse to ``"_"`` so
    single-instance setups behave exactly as before this attribution was added.
    """
    if not isinstance(arr_instance, str):
        return "_"
    token = arr_instance.replace("|", "_").replace(":", "_").strip()
    return token or "_"


def _is_duplicate_webhook_event(db: Session, parsed_payload: Dict[str, Any], *, commit: bool = True) -> bool:
    now_ts = int(datetime.now(timezone.utc).timestamp())
    cutoff_ts = now_ts - PLEX_WEBHOOK_DEDUPE_WINDOW_SECONDS

    # The dedupe identity leads with the resolved Arr instance, then keys on the
    # external media ID when present (collision-proof) or normalized title+year when
    # not. Season IS part of the identity for series: Sonarr fires one webhook per
    # episode import, so per-episode webhooks for the same season collapse to a single
    # job, while different seasons each get their own slot. Movies have season=None,
    # so it has no effect on movie dedup.
    record = _webhook_dedupe_record(parsed_payload)
    identity = _webhook_dedupe_identity(record)

    pruned_cache = _load_pruned_webhook_dedupe_cache(db, cutoff_ts)

    is_duplicate = identity in pruned_cache
    record["ts"] = now_ts
    pruned_cache[identity] = record

    upsert_setting(db, SETTING_PLEX_WEBHOOK_DEDUPE_CACHE, json.dumps(pruned_cache))
    if commit:
        db.commit()

    return is_duplicate


# Webhook jobs by season (the dedupe identity): the episodes later webhooks named while a job had it.
# Kept in the database: the web app and the jobs both change it.
SETTING_PLEX_WEBHOOK_SEASON_JOBS = "plex_webhook_season_jobs"
LATE_HANDED = "handed"      # the job on the season takes the episodes
LATE_EPISODES = "episodes"  # a job for the episodes alone: the season's posters are done
LATE_FULL = "full"          # a whole job: none has done the season's posters


class _SeasonJobs:
    """The season records by season, and the number of the last claim given out."""

    def __init__(self, saved: Optional[str]) -> None:
        record = json.loads(saved) if saved else {}
        self.claims = int(record.get("claims") or 0)
        self.seasons: Dict[str, Dict[str, Any]] = record.get("seasons") or {}
        for entry in self.seasons.values():
            for held in ("seen", "late"):
                entry[held] = {tuple(int(part) for part in number.split(":")): files for number, files in entry[held].items()}

    def next_claim(self) -> int:
        self.claims += 1
        return self.claims

    def saved(self) -> str:
        seasons = {
            key: {**entry, **{held: {f"{number[0]}:{number[1]}": files for number, files in entry[held].items()} for held in ("seen", "late")}}
            for key, entry in self.seasons.items()
        }
        return json.dumps({"claims": self.claims, "seasons": seasons})


@contextmanager
def _season_jobs(db: Session, *, commit: bool = True) -> Iterator[_SeasonJobs]:
    """The season records, read under the database's write lock and saved on the way out, so no
    two of the web app and the jobs change an older copy. commit=False leaves the save, and the
    lock, to the caller's own commit."""
    key = {"key": SETTING_PLEX_WEBHOOK_SEASON_JOBS}
    try:
        # A write comes first: it takes the lock, and the read after it sees what the last writer saved
        db.execute(text("UPDATE settings SET value = value WHERE key = :key"), key)
        before = db.execute(text("SELECT value FROM settings WHERE key = :key"), key).scalar()
        record = _SeasonJobs(before)
        yield record
        after = record.saved()
        if before is None:
            if record.claims:
                db.execute(text("INSERT INTO settings (key, value) VALUES (:key, :value)"), {**key, "value": after})
        elif after != before:
            db.execute(text("UPDATE settings SET value = :value WHERE key = :key"), {**key, "value": after})
        if commit:
            db.commit()
    except BaseException:
        if commit:
            db.rollback()
        raise


def _webhook_season_key(parsed_payload: Dict[str, Any]) -> str:
    return _webhook_dedupe_identity(_webhook_dedupe_record(parsed_payload))


def _payload_episodes(parsed_payload: Dict[str, Any]) -> Dict[Tuple[int, int], str]:
    """The episodes a webhook names, each with the names of the files it came in."""
    files = "|".join(sorted(re.split(r"[\\/]", str(path))[-1].strip() for path in parsed_payload.get("episode_files") or []))
    return {(int(pair[0]), int(pair[1])): files for pair in parsed_payload.get("imported_episodes") or []}


def _episode_names(numbers: Any) -> str:
    return ", ".join(card_key(int(season), int(number)) for season, number in sorted(tuple(pair) for pair in numbers))


def _late_episodes_matter(db: Session) -> bool:
    """Is there anything to do for one more episode of a season: a card to send or its own image to badge?"""
    if _is_webhook_cards_enabled(db):
        return True
    from services.overlays.base import CANVAS_CARD
    from services.overlays.config import load_config

    config = load_config(db)
    return bool(config.get("enabled") and config.get("badge_server_cards")) and any(
        kind.get("enabled") and any(overlay.get("enabled", True) and overlay.get("canvas") == CANVAS_CARD for overlay in kind.get("overlays") or [])
        for kind in config.get("types", {}).values()
    )


def _claim_webhook_season(db: Session, parsed_payload: Dict[str, Any], *, commit: bool = True) -> None:
    """A show's webhook the dedupe cache calls new: its job has the season from here on."""
    if parsed_payload.get("media_type") != "show":
        return
    key, episodes, now = _webhook_season_key(parsed_payload), _payload_episodes(parsed_payload), time.time()
    with _season_jobs(db, commit=commit) as jobs:
        for idle in [k for k, entry in jobs.seasons.items() if not entry["busy"] and now - entry["at"] > PLEX_WEBHOOK_DEDUPE_WINDOW_SECONDS]:
            del jobs.seasons[idle]
        old = jobs.seasons.get(key)
        # Episodes still waiting for a job that is queued behind this one's window go with this job
        late = {number: files for number, files in (old["late"] if old and old["busy"] else {}).items() if number not in episodes}
        claim = jobs.next_claim()
        jobs.seasons[key] = {"claim": claim, "job": None, "busy": True, "settled": False, "seen": {**late, **episodes}, "late": late, "at": now}
    parsed_payload["season_claim"] = [key, claim]


def _late_webhook_episodes(db: Session, parsed_payload: Dict[str, Any], *, commit: bool = True) -> Optional[str]:
    """What a webhook inside the dedupe window still brings: None when a job has been given all
    its episodes, else LATE_HANDED, or LATE_EPISODES / LATE_FULL for a job of its own."""
    episodes = _payload_episodes(parsed_payload)
    if not episodes or parsed_payload.get("media_type") != "show" or not _late_episodes_matter(db):
        return None
    key = _webhook_season_key(parsed_payload)
    with _season_jobs(db, commit=commit) as jobs:
        entry = jobs.seasons.get(key)
        owner = entry["job"] if entry and entry["busy"] else None
        # A job stopped while it was queued never gives its season back
        if owner is not None and db.query(Job.id).filter(Job.id == owner, Job.status.in_(JOB_STATUSES_ACTIVE)).first() is None:
            entry["busy"] = False
        new = {number: files for number, files in episodes.items() if entry is None or entry["seen"].get(number) != files}
        if not new:
            return None
        if entry is None:
            entry = jobs.seasons[key] = {"claim": 0, "job": None, "busy": False, "settled": False, "seen": {}, "late": {}, "at": 0.0}
        entry["seen"].update(new)
        entry["at"] = time.time()
        if entry["busy"]:
            entry["late"].update(new)
            return LATE_HANDED
        entry["busy"], entry["job"], entry["claim"] = True, None, jobs.next_claim()
        parsed_payload["season_claim"] = [key, entry["claim"]]
        parsed_payload["episodes_only"] = bool(entry["settled"])
        return LATE_EPISODES if entry["settled"] else LATE_FULL


def _own_season_entry(jobs: _SeasonJobs, parsed_payload: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The season record of the job this payload belongs to."""
    claim = parsed_payload.get("season_claim")
    entry = jobs.seasons.get(claim[0]) if claim else None
    return entry if entry is not None and entry["claim"] == claim[1] else None


def _webhook_season_job(db: Session, parsed_payload: Dict[str, Any], job_id: int) -> None:
    if not parsed_payload.get("season_claim"):
        return
    with _season_jobs(db) as jobs:
        entry = _own_season_entry(jobs, parsed_payload)
        if entry is not None:
            entry["job"] = job_id


def _merge_late_episodes(db: Session, parsed_payload: Dict[str, Any]) -> List[List[int]]:
    """Add the episodes later webhooks handed to this job to its payload. Returns the ones added."""
    if not parsed_payload.get("season_claim"):
        return []
    with _season_jobs(db) as jobs:
        entry = _own_season_entry(jobs, parsed_payload)
        if entry is None or not entry["late"]:
            return []
        late, entry["late"] = entry["late"], {}
    imported = [list(pair) for pair in parsed_payload.get("imported_episodes") or []]
    added = [list(number) for number in sorted(late) if list(number) not in imported]
    parsed_payload["imported_episodes"] = imported + added
    parsed_payload["episode_files"] = [*(parsed_payload.get("episode_files") or []), *sorted({name for files in late.values() for name in files.split("|") if name})]
    return added


def _close_webhook_season(db: Session, parsed_payload: Dict[str, Any], *, settled: bool = False, chain: bool = True) -> Optional[Dict[str, Any]]:
    """A job gives its season back. Episodes handed to it after its last look come back as the
    payload of a job for them, which has the season from then on; chain=False lets them go."""
    if not parsed_payload.get("season_claim"):
        return None
    with _season_jobs(db) as jobs:
        entry = _own_season_entry(jobs, parsed_payload)
        if entry is None:
            return None
        entry["settled"] = bool(entry["settled"] or settled)
        entry["at"] = time.time()
        late, entry["late"] = entry["late"], {}
        if not late or not chain:
            entry["busy"], entry["job"] = False, None
            return None
        entry["job"], entry["claim"] = None, jobs.next_claim()
        return {
            **parsed_payload,
            "imported_episodes": [list(number) for number in sorted(late)],
            "episode_files": sorted({name for files in late.values() for name in files.split("|") if name}),
            "replaced_episode_files": [],
            "is_upgrade": False,
            "season_claim": [parsed_payload["season_claim"][0], entry["claim"]],
            "episodes_only": entry["settled"],
        }


def _clear_webhook_dedupe_cache(
    db: Session,
    *,
    clear_all: bool = False,
    instance: Optional[str] = None,
    source: Optional[str] = None,
    event_type: Optional[str] = None,
    media_type: Optional[str] = None,
    title: Optional[str] = None,
    year: Optional[int] = None,
    season_number: Optional[int] = None,
) -> Dict[str, Any]:
    now_ts = int(datetime.now(timezone.utc).timestamp())
    cutoff_ts = now_ts - PLEX_WEBHOOK_DEDUPE_WINDOW_SECONDS

    instance_key = _dedupe_instance_token(instance) if isinstance(instance, str) and instance.strip() else None
    source_key = source.strip().lower() if isinstance(source, str) and source.strip() else None
    event_key = event_type.strip().lower() if isinstance(event_type, str) and event_type.strip() else None
    media_key = media_type.strip().lower() if isinstance(media_type, str) and media_type.strip() else None
    title_key = normalize_titles(title) if isinstance(title, str) and title.strip() else None
    year_key = year if isinstance(year, int) else None
    season_key = season_number if isinstance(season_number, int) else None

    pruned_cache = _load_pruned_webhook_dedupe_cache(db, cutoff_ts)

    filtered_cache: Dict[str, Dict[str, Any]] = {}
    removed = 0

    for identity, entry in pruned_cache.items():
        if clear_all:
            removed += 1
            continue

        # Legacy bare-timestamp entries carry no structured fields; leave them on any
        # field-scoped clear (they expire within the window on their own).
        if entry.get("legacy"):
            filtered_cache[identity] = entry
            continue

        if instance_key and _dedupe_instance_token(entry.get("instance")) != instance_key:
            filtered_cache[identity] = entry
            continue
        if source_key and str(entry.get("source") or "") != source_key:
            filtered_cache[identity] = entry
            continue
        if event_key and str(entry.get("event") or "") != event_key:
            filtered_cache[identity] = entry
            continue
        if media_key and str(entry.get("media") or "") != media_key:
            filtered_cache[identity] = entry
            continue
        if title_key and str(entry.get("title") or "") != title_key:
            filtered_cache[identity] = entry
            continue
        if year_key is not None and entry.get("year") != year_key:
            filtered_cache[identity] = entry
            continue
        if season_key is not None and entry.get("season") != season_key:
            filtered_cache[identity] = entry
            continue

        removed += 1

    upsert_setting(db, SETTING_PLEX_WEBHOOK_DEDUPE_CACHE, json.dumps(filtered_cache))
    db.commit()

    return {
        "success": True,
        "removed": removed,
        "remaining": len(filtered_cache),
        "window_seconds": PLEX_WEBHOOK_DEDUPE_WINDOW_SECONDS,
        "cleared_all": clear_all,
    }


def _search_webhook_dedupe_entries(
    db: Session,
    *,
    query: str = "",
    media_type: Optional[str] = None,
    limit: int = 25,
) -> Dict[str, Any]:
    now_ts = int(datetime.now(timezone.utc).timestamp())
    cutoff_ts = now_ts - PLEX_WEBHOOK_DEDUPE_WINDOW_SECONDS

    query_normalized = normalize_titles(query.strip()) if isinstance(query, str) and query.strip() else ""
    media_type_normalized = media_type.strip().lower() if isinstance(media_type, str) and media_type.strip() else None
    safe_limit = max(1, min(int(limit), 100))

    pruned_cache = _load_pruned_webhook_dedupe_cache(db, cutoff_ts)

    entries: list[Dict[str, Any]] = []
    for identity, entry in pruned_cache.items():
        # Legacy bare-timestamp entries carry no structured fields to display.
        if entry.get("legacy"):
            continue

        key_media = str(entry.get("media") or "")
        if media_type_normalized and key_media != media_type_normalized:
            continue

        instance_value = entry.get("instance") or None
        year_value = entry.get("year") if isinstance(entry.get("year"), int) else None
        haystack = " ".join(
            part
            for part in [
                instance_value,
                str(entry.get("source") or ""),
                str(entry.get("event") or ""),
                key_media,
                str(entry.get("title") or ""),
                str(year_value) if year_value is not None else "",
                str(entry.get("id") or ""),
            ]
            if part
        ).strip()
        if query_normalized and query_normalized not in haystack:
            continue

        last_seen = datetime.fromtimestamp(int(entry.get("ts", 0)), timezone.utc).isoformat()

        entries.append(
            {
                "instance": instance_value,
                "source": str(entry.get("source") or ""),
                "event_type": str(entry.get("event") or ""),
                "media_type": key_media,
                "media_id": entry.get("id"),
                "title": str(entry.get("title") or ""),
                "year": year_value,
                "season_number": entry.get("season") if isinstance(entry.get("season"), int) else None,
                "dedupe_key": identity,
                "last_seen_at": last_seen,
            }
        )

    entries.sort(key=lambda item: str(item.get("last_seen_at") or ""), reverse=True)
    limited_entries = entries[:safe_limit]

    return {
        "query": query,
        "media_type": media_type_normalized,
        "count": len(limited_entries),
        "total": len(entries),
        "window_seconds": PLEX_WEBHOOK_DEDUPE_WINDOW_SECONDS,
        "items": limited_entries,
    }


def _format_match_detail(stats: Dict[str, Any], *, dry_run: bool = False, waits_for: str = "a season") -> str:
    """What happened to every scanned file, in buckets that sum to the scan. Shared by
    the full, webhook and single-item sites."""
    scanned = int(stats.get("scanned", 0))
    if not any(key in stats for key in ("uploaded_files", "already_current", "awaiting_plex")):
        matched = int(stats.get("matched", 0))
        return f"{scanned:,} file(s): {matched:,} matched, {max(0, scanned - matched):,} unmatched"

    uploaded_files = int(stats.get("uploaded_files", 0))
    already_current = int(stats.get("already_current", 0))
    awaiting = int(stats.get("awaiting_plex", 0))
    errors = int(stats.get("errors", 0))
    unmatched = max(0, scanned - uploaded_files - already_current - awaiting - errors)

    parts = [f"{uploaded_files:,} {'would upload' if dry_run else 'uploaded'}"]
    if already_current:
        parts.append(f"{already_current:,} already current")
    if awaiting:
        parts.append(f"{awaiting:,} waiting for {waits_for}")
    if unmatched:
        reasons_text = format_unmatched_reasons(stats.get("unmatched_reasons"))
        parts.append(f"{unmatched:,} unmatched ({reasons_text})" if reasons_text else f"{unmatched:,} unmatched")
    if errors:
        parts.append(f"{errors:,} errored")

    return f"{scanned:,} file(s): " + ", ".join(parts)


def _discord_outcome_fields(
    kind: str,
    stats: Dict[str, Any],
    *,
    dry_run: bool,
    type_counts: list,
) -> list:
    """Discord fields for one half of a run, shared so both halves read alike. kind is
    the field-name noun, already plural or mass ("Posters"/"Artwork"). Unmatched files
    are left out — expected, unchanging, and broken down in the log instead."""
    uploaded_files = int(stats.get("uploaded_files", 0))
    already_current = int(stats.get("already_current", 0))
    awaiting = int(stats.get("awaiting_plex", 0))
    # Only files with a Plex target; the raw scan counts unmatched ones too.
    applicable = uploaded_files + already_current + awaiting
    verb = "would upload" if dry_run else "uploaded"

    # Discord packs 3 inline fields per row; pad so each block starts a new row.
    def _pad(rows: list) -> None:
        while len(rows) % 3:
            rows.append({"name": "\u200b", "value": "\u200b", "inline": True})

    fields = [
        {"name": f"{kind} {verb}", "value": f"{uploaded_files:,} of {applicable:,}", "inline": True},
        {"name": f"{kind} already current", "value": f"{already_current:,}", "inline": True},
    ]
    _pad(fields)
    if uploaded_files:
        # Zero types are dropped; a row of "Seasons: 0, Collections: 0" says nothing.
        fields += [
            {"name": label, "value": f"{int(count):,}", "inline": True}
            for label, count in type_counts if int(count)
        ]
        _pad(fields)
    if awaiting:
        waits_for = "a season" if kind == "Posters" else "an episode"
        fields.append({
            "name": f"{kind} waiting for {waits_for}",
            "value": f"{awaiting:,} for {waits_for.split()[-1]}s that are not on the server",
            "inline": False,
        })
    return fields


SETTING_ASSET_UPLOAD_STATS = "asset_upload_stats"


def _instance_fields(by_instance: Any, *, dry_run: bool) -> list:
    """One field per media server with what it got this run, so Plex and Jellyfin read apart."""
    if not isinstance(by_instance, dict) or not by_instance:
        return []
    verb = "would upload" if dry_run else "uploaded"
    fields = []
    for name, row in sorted(by_instance.items()):
        if not isinstance(row, dict):
            continue
        lines = [f"Posters: {int(row.get('posters_uploaded', 0)):,} {verb}, {int(row.get('posters_current', 0)):,} already current"]
        if int(row.get("artwork_uploaded", 0)) or int(row.get("artwork_current", 0)):
            lines.append(f"Artwork: {int(row.get('artwork_uploaded', 0)):,} {verb}, {int(row.get('artwork_current', 0)):,} already current")
        fields.append({"name": media_server_label(str(row.get("type") or ""), str(name)), "value": "\n".join(lines), "inline": False})
    return fields


def _did_not_answer_fields(servers: Any) -> list:
    """One field naming the media servers a run went on without; nothing when every server answered."""
    names = ", ".join(str(server) for server in servers) if isinstance(servers, list) else ""
    return [{"name": "⚠️ Did Not Answer", "value": names, "inline": False}] if names else []


def build_asset_upload_embed(stats: Dict[str, Any], *, dry_run: bool) -> Dict[str, Any]:
    """description/fields/color for the asset upload embed, shared by the standalone job
    and the workflow step so both report the same run the same way."""
    artwork = stats.get("artwork") if isinstance(stats.get("artwork"), dict) else {}
    artwork_scanned = int(artwork.get("scanned", 0))
    by_type = artwork.get("by_type") if isinstance(artwork.get("by_type"), dict) else {}
    # Every count here is files: a file sent to two servers is one upload, and the per-server fields split it.
    counts = stats.get("media_file_counts") if isinstance(stats.get("media_file_counts"), dict) else {}
    uploaded_count = int(stats.get("uploaded_files", 0))
    artwork_uploaded = int(artwork.get("uploaded_files", 0))
    mode_label = "Dry Run" if dry_run else "Live"

    fields = _discord_outcome_fields(
        "Posters", stats, dry_run=dry_run,
        type_counts=[
            ("Movies", int(counts.get("movies", 0))),
            ("Shows", int(counts.get("shows", 0))),
            ("Seasons", int(counts.get("seasons", 0))),
            ("Collections", int(counts.get("collections", 0))),
        ],
    )
    if artwork_scanned:
        fields += _discord_outcome_fields(
            "Artwork", artwork, dry_run=dry_run,
            type_counts=[
                ("Logos", int(by_type.get("logo", 0))),
                ("Backgrounds", int(by_type.get("background", 0))),
                ("Squareart", int(by_type.get("squareart", 0))),
                ("Episode cards", int(by_type.get("card", 0))),
            ],
        )
    fields += _instance_fields(stats.get("by_instance"), dry_run=dry_run)
    skipped_fields = _did_not_answer_fields(stats.get("servers_skipped"))
    fields += skipped_fields
    fields.append({"name": "Mode", "value": mode_label, "inline": True})

    year_discrepancy_text = _format_year_discrepancy_text(stats.get("year_discrepancies", []) or [])
    if year_discrepancy_text:
        fields.append({"name": "⚠️ Year Discrepancy", "value": year_discrepancy_text, "inline": False})

    return {
        "description": _asset_upload_description(
            uploaded_count=uploaded_count,
            artwork_uploaded=artwork_uploaded,
            posters_current=int(stats.get("already_current", 0)),
            artwork_current=int(artwork.get("already_current", 0)),
            artwork_scanned=artwork_scanned,
            mode_label=mode_label,
            dry_run=dry_run,
        ),
        "fields": fields,
        "color": 0xFFB74D if year_discrepancy_text or skipped_fields else 0x4CAF50,
    }


def _asset_upload_description(
    *,
    uploaded_count: int,
    artwork_uploaded: int,
    posters_current: int,
    artwork_current: int,
    artwork_scanned: int,
    mode_label: str,
    dry_run: bool,
) -> str:
    """One line saying what the run did. Uploading nothing is normal once a library is
    settled, and "0 poster(s) uploaded" reads as failure — say what held instead."""
    mode = mode_label.lower()
    if uploaded_count or artwork_uploaded:
        bits = [f"{uploaded_count:,} poster(s)"] if uploaded_count else []
        if artwork_uploaded:
            bits.append(f"{artwork_uploaded:,} artwork file(s)")
        return " and ".join(bits) + f" {'would upload' if dry_run else 'uploaded'} ({mode})"

    current = [f"{posters_current:,} poster(s)"] if posters_current else []
    if artwork_scanned and artwork_current:
        current.append(f"{artwork_current:,} artwork file(s)")
    if current:
        return "Nothing to upload — " + " and ".join(current) + f" already current ({mode})"
    return f"Nothing uploaded ({mode})"


class _UploadPath(NamedTuple):
    """One way into an upload, and what it is called."""

    log_name: str  # the job's own log
    section: str  # the log section: "<section> Job 7", then "<section> Complete" or "<section> Stopped"
    job_name: str  # "<job_name> 7 not found in database"
    failure: str  # the log line of a failure
    error_source: Optional[str]  # names the path in a failure notification; None sends none


_FULL_UPLOAD = _UploadPath("Asset Upload", "Asset Upload", "Asset upload job", "Asset upload job failed", "asset_upload.full")
_WEBHOOK_UPLOAD = _UploadPath("Asset Upload Webhook", "Webhook Upload", "Webhook job", "Webhook upload failed", "asset_upload.webhook")
_SINGLE_UPLOAD = _UploadPath("Asset Upload Single", "Single Upload", "Single upload job", "Single upload failed", None)


class _UploadRun:
    """What an upload job's body works with: its session, its job row and its upload service."""

    def __init__(self, db: Session, job_id: int, path: _UploadPath) -> None:
        self.db = db
        self.job_id = job_id
        self.path = path
        self.job: Optional[Job] = None
        self.service: Any = None  # the body leaves its AssetUploadService here for the cleanup

    def find_job(self) -> Optional[Job]:
        """The job's row. None, with a log line, when it is gone: the body returns then."""
        self.job = self.db.query(Job).filter(Job.id == self.job_id).first()
        if not self.job:
            log_error(LogTags.UPLOADER, f"{self.path.job_name} {self.job_id} not found in database")
        return self.job

    def start(self, message: str, *, progress: int) -> None:
        """Marks the job running and opens its log section."""
        update_job_state(self.db, self.job, status=JOB_STATUS_RUNNING, message=message, progress=progress)
        log_section_start(LogTags.UPLOADER, f"{self.path.section} Job {self.job_id}")


@contextmanager
def _upload_job(
    job_id: int,
    path: _UploadPath,
    *,
    notify: bool = True,
    failure_fields: Callable[[], List[Dict[str, Any]]] = list,
    at_end: Optional[Callable[[Session, bool, bool], None]] = None,
) -> Iterator[_UploadRun]:
    """The start and the end every upload job shares. Opens the job's session and log and leaves
    the work to the body. A stop is recorded and passed on. A failure is logged, sent out (unless
    `notify` is off or the path sends none) and recorded on the job. Either way the service lets
    go of what it kept, `at_end` hears how the job went (settled, stopped), and the log and the
    session are closed."""
    db = SessionLocal()
    handler_id = add_job_log_handler("asset_upload", job_id, path.log_name)
    run = _UploadRun(db, job_id, path)
    success = False
    stopped = False

    try:
        yield run
        success = bool(run.job)
    except JobCancelled:
        stopped = True
        db.rollback()
        finalize_job_cancelled(db, job_id)
        log_section_end(LogTags.UPLOADER, f"{path.section} Stopped")
        raise
    except Exception as e:
        log_error(LogTags.UPLOADER, f"{path.failure}: {e}\n{traceback.format_exc()}")
        if notify and path.error_source:
            send_notification(
                db,
                feature_key="asset_upload",
                event_type="error",
                title="Asset Upload Failed",
                description=str(e),
                fields=[*failure_fields(), {"name": "Job ID", "value": str(job_id), "inline": True}],
                color=0xF44336,
            )
            send_major_error_notification(
                db,
                source=path.error_source,
                message=str(e),
                job_id=job_id,
            )
        _mark_job_failed(
            db,
            job_id=job_id,
            completion_label=f"{path.section.capitalize()} failed",
            error_message=str(e),
            failure_context=path.section.lower(),
        )
    finally:
        service = run.service
        if service is not None:
            try:
                service.finish_overlays()  # what the overlay engine learned (TMDB records, badge state) outlives the job
            except Exception:  # nosec B110
                pass
            try:
                service.invalidate_preflight_cache()
                service.invalidate_local_assets_cache()
                service.invalidate_arr_availability_cache()
                service.invalidate_record_cache()
            except Exception:  # nosec B110
                pass
        if at_end:
            at_end(db, success, stopped)
        remove_job_log_handler(handler_id, "asset_upload", success=success)
        db.close()


def _upload_progress(
    db: Session,
    job: Job,
    job_id: int,
    label: str,
    *,
    start: int,
    end: int,
    about: str = "",
    dry_run: bool = False,
    relay: bool = False,
) -> Callable[[int, int, Dict[str, int], str], None]:
    """What an upload job gives the service to hear how far it is. Moves the job's bar between
    `start` and `end` whenever it rises, with an "N/M processed" message. With `relay` (the full
    run) the service's own line is shown when it sends one, and the job is written at least every
    1.25 seconds. Each report is also where a stop request is noticed."""
    last_progress = int(job.progress or 0)
    last_emit_time = 0.0
    upload_label = "would_upload" if dry_run else "uploaded"

    def report(processed: int, total: int, stats: Dict[str, int], message: str) -> None:
        nonlocal last_progress, last_emit_time
        check_cancelled(job_id)
        normalized_total, next_progress = _calculate_scaled_progress(
            processed=processed,
            total=total,
            progress_start=start,
            progress_end=end,
            last_progress=last_progress,
        )
        now = time.monotonic() if relay else 0.0
        due = relay and (now - last_emit_time) >= 1.25
        if next_progress == last_progress and processed < normalized_total and not due:
            return

        state_message = (
            f"{label}: {processed}/{normalized_total} processed{f' for {about}' if about else ''} | "
            f"matched={int(stats.get('matched', 0))}, "
            f"{upload_label}={int(stats.get(upload_label, 0))}, "
            f"skipped={int(stats.get('skipped', 0))}, "
            f"errors={int(stats.get('errors', 0))}"
        )
        if relay and message:
            state_message = message

        update_job_state(
            db,
            job,
            progress=next_progress,
            message=state_message,
        )
        last_progress = next_progress
        last_emit_time = now

    return report


def run_asset_upload_background_job(
    job_id: int,
    dry_run: bool = False,
    reapply: bool = False,
    remove_overlay_label: bool = False,
    skip_discord: bool = False,
) -> None:
    with _upload_job(job_id, _FULL_UPLOAD, notify=not skip_discord) as run:
        db = run.db
        job = run.find_job()
        if not job:
            return

        run.start(
            format_start_message(
                "Asset upload",
                dry_run=dry_run,
                qualifier="(reapply)" if reapply else None,
            ),
            progress=5,
        )

        service = run.service = AssetUploadService(db, upload_delay_ms=_get_manual_upload_delay_ms(db))

        progress_callback = _upload_progress(
            db, job, job_id, "Asset upload dry run" if dry_run else "Asset upload",
            start=10, end=95, dry_run=dry_run, relay=True,
        )

        result = service.run_full_upload(
            dry_run=dry_run,
            reapply=reapply,
            remove_overlay_label=remove_overlay_label,
            progress_callback=progress_callback,
        )

        if not result.get("success", False):
            raise Exception(result.get("error", "Asset upload failed"))

        stats = result.get("stats", {})
        # Artwork uploads are counted separately from posters (stats["artwork"]); surface
        # them wherever poster counts are reported, or a run looks like it did nothing.
        artwork_stats = stats.get("artwork", {}) if isinstance(stats.get("artwork"), dict) else {}
        artwork_scanned = int(artwork_stats.get("scanned", 0))
        artwork_uploaded = int(artwork_stats.get("would_upload" if dry_run else "uploaded", 0))
        uploaded_label = "would_upload" if dry_run else "uploaded"
        uploaded_count = int(stats.get(uploaded_label, 0))
        matched_count = int(stats.get("matched", 0))
        scanned_count = int(stats.get("scanned", 0))
        unmatched_reasons = stats.get("unmatched_reasons", {}) if isinstance(stats.get("unmatched_reasons"), dict) else {}
        match_detail = _format_match_detail(stats, dry_run=dry_run)
        main_assets = int(stats.get("main_assets", 0))
        season_assets = int(stats.get("season_assets", 0))
        library_totals = stats.get("library_totals", [])
        media_upload_counts = stats.get("media_upload_counts", {}) if isinstance(stats.get("media_upload_counts", {}), dict) else {}
        movies_uploaded = int(media_upload_counts.get("movies", 0))
        shows_uploaded = int(media_upload_counts.get("shows", 0))
        seasons_uploaded = int(media_upload_counts.get("seasons", 0))
        collections_uploaded = int(media_upload_counts.get("collections", 0))

        update_job_state(
            db,
            job,
            status=JOB_STATUS_COMPLETED,
            progress=100,
            message=format_complete_message(
                "Asset upload",
                (
                    f"({'dry run' if dry_run else 'live'}): poster {match_detail}"
                    + (
                        f" | artwork {_format_match_detail(artwork_stats, dry_run=dry_run, waits_for='an episode')}"
                        if artwork_scanned
                        else ""
                    )
                    + _did_not_answer_note(stats.get("servers_skipped"))
                ),
            ),
            completed_at=datetime.now(timezone.utc),
        )

        log_success(
            LogTags.UPLOADER,
            "Asset upload completed",
            dry_run=dry_run,
            reapply=reapply,
            remove_overlay_label=remove_overlay_label,
            scanned=scanned_count,
            matched=matched_count,
            uploaded=uploaded_count,
            plex_targets=int(stats.get("plex_targets", 0)),
            multi_library_assets=int(stats.get("multi_library_assets", 0)),
            unmatched=max(0, scanned_count - matched_count),
            **{f"unmatched_{reason}": int(count) for reason, count in unmatched_reasons.items() if int(count or 0)},
            assets_main=main_assets,
            assets_season=season_assets,
            movies=movies_uploaded,
            shows=shows_uploaded,
            seasons=seasons_uploaded,
            collections=collections_uploaded,
            skipped=int(stats.get("skipped", 0)),
            errors=int(stats.get("errors", 0)),
            artwork_scanned=artwork_scanned,
            artwork_uploaded=artwork_uploaded,
        )

        summary_label = "would_upload" if dry_run else "uploaded"
        log_info(
            LogTags.UPLOADER,
            (
                f"Upload totals (final): {summary_label} | "
                f"movies={movies_uploaded}, shows={shows_uploaded}, "
                f"seasons={seasons_uploaded}, collections={collections_uploaded}, total={uploaded_count}"
            ),
        )

        for line in format_outcome_breakdown(
            "poster",
            stats,
            dry_run=dry_run,
            scanned_detail=f" ({main_assets:,} title poster(s), {season_assets:,} season poster(s))",
        ):
            log_info(LogTags.UPLOADER, line)

        plex_targets = int(stats.get("plex_targets", 0))
        multi_library = int(stats.get("multi_library_assets", 0))
        if plex_targets:
            log_info(
                LogTags.UPLOADER,
                f"Matched files resolved to {plex_targets:,} Plex item(s)"
                + (f"; {multi_library:,} file(s) match the same title in 2+ libraries" if multi_library else ""),
            )

        # Same block, same wording — logged here so artwork sits next to the poster one.
        if artwork_scanned:
            for line in artwork_summary_lines(artwork_stats, dry_run=dry_run):
                log_info(LogTags.UPLOADER, line)

        if isinstance(library_totals, list) and library_totals:
            log_info(LogTags.UPLOADER, "Library summary (final)")
            for row in sorted(
                library_totals,
                key=lambda entry: (
                    str(entry.get("instance", "")),
                    str(entry.get("library", "")),
                    str(entry.get("section_type", "")),
                ),
            ):
                instance_name = str(row.get("instance", "Unknown"))
                library_name = str(row.get("library", "Unknown"))
                section_type = str(row.get("section_type", "unknown"))
                items = int(row.get("items", 0))
                collections = int(row.get("collections", 0))
                log_info(
                    LogTags.UPLOADER,
                    f"- {instance_name} / {library_name} ({section_type}) | items={items}, collections={collections}"
                    + (f", no ids={int(row.get('no_ids', 0))}" if int(row.get("no_ids", 0) or 0) else ""),
                )

        if stats.get("servers_skipped"):
            log_warning(
                LogTags.UPLOADER,
                f"This run went on without {', '.join(stats['servers_skipped'])}, which did not answer; "
                "the next run sends what that server is missing",
            )

        embed = build_asset_upload_embed(stats, dry_run=dry_run)
        # The workflow suppresses this notification and rebuilds the embed from these.
        try:
            upsert_setting(db, SETTING_ASSET_UPLOAD_STATS, json.dumps({
                **{k: v for k, v in stats.items() if k not in {"library_totals"}},
                "dry_run": dry_run,
            }, default=str))
            db.commit()  # upsert_setting only stages
        except Exception as e:
            db.rollback()
            log_warning(LogTags.UPLOADER, f"Could not persist upload stats for workflow reporting: {e}")

        if not skip_discord:
            send_notification(
                db,
                feature_key="asset_upload",
                event_type="success",
                title="Asset Upload Completed",
                description=embed["description"],
                fields=embed["fields"],
                color=embed["color"],
            )

        _finish_overlays(service)  # the overlay summary reads inside the section, before its end line
        log_section_end(LogTags.UPLOADER, "Asset Upload Complete")

def _finish_overlays(service: Any) -> None:
    """Log the overlay engine's summary and keep what it learned. Never fails the job."""
    try:
        service.finish_overlays()
    except Exception:  # nosec B110
        pass


def _has_destination_assets_for_target(
    service: AssetUploadService,
    media_type: str | None,
    title: str | None,
    parsed_payload: Dict[str, Any],
    target_season_number: Optional[int],
) -> bool:
    try:
        destination_dir = service._get_destination_dir()
        destination_assets = service._get_local_assets(destination_dir)
        matched_assets = service._select_local_assets_for_target(
            destination_assets,
            media_type=str(media_type or "").strip().lower(),
            title=str(title or "").strip(),
            year=parsed_payload.get("year"),
            season_number=target_season_number,
            tmdb_id=parsed_payload.get("tmdb_id"),
            tvdb_id=parsed_payload.get("tvdb_id"),
            imdb_id=parsed_payload.get("imdb_id"),
        )
        return bool(matched_assets)
    except Exception:
        return False


def _has_destination_cards_for_target(
    service: AssetUploadService,
    title: str | None,
    parsed_payload: Dict[str, Any],
    season_number: Optional[int],
) -> bool:
    """True when the show has a placed episode card to send: its imported season's, or any when no season is named."""
    try:
        cards = service._select_local_assets_for_target(
            service._get_local_cards(service._get_destination_dir()),
            media_type="show",
            title=str(title or "").strip(),
            year=parsed_payload.get("year"),
            season_number=None,
            tmdb_id=parsed_payload.get("tmdb_id"),
            tvdb_id=parsed_payload.get("tvdb_id"),
            imdb_id=parsed_payload.get("imdb_id"),
        )
        return bool(service._cards_of_season([c for c in cards if c.get("asset_type") == "episode"], season_number))
    except Exception:
        return False


def _has_destination_artwork_for_target(
    service: AssetUploadService,
    media_type: str | None,
    title: str | None,
    parsed_payload: Dict[str, Any],
) -> bool:
    """True when the title has a placed logo, background or square art to send."""
    try:
        return bool(service._select_local_assets_for_target(
            service._get_local_artwork(service._get_destination_dir()),
            media_type=str(media_type or "").strip().lower(),
            title=str(title or "").strip(),
            year=parsed_payload.get("year"),
            season_number=None,
            tmdb_id=parsed_payload.get("tmdb_id"),
            tvdb_id=parsed_payload.get("tvdb_id"),
            imdb_id=parsed_payload.get("imdb_id"),
        ))
    except Exception:
        return False


def _imported_cards_waiting(service: AssetUploadService, title: str | None, parsed_payload: Dict[str, Any]) -> Dict[str, list[str]]:
    """The imported episodes whose placed card a server cannot take yet, with the servers that
    have not scanned the episode in: {'S02E05': ["Jellyfin 'main'"]}."""
    imported = parsed_payload.get("imported_episodes") or []
    if not imported:
        return {}
    try:
        return service.cards_awaiting_scan(
            imported,
            title=str(title or "").strip(),
            year=parsed_payload.get("year"),
            tmdb_id=parsed_payload.get("tmdb_id"),
            tvdb_id=parsed_payload.get("tvdb_id"),
            imdb_id=parsed_payload.get("imdb_id"),
        )
    except Exception:
        return {}


def _cards_waiting_text(waiting: Dict[str, list[str]]) -> str:
    """"Jellyfin 'main' has not scanned S02E05 yet" for the cards still waiting."""
    servers = sorted({server for names in waiting.values() for server in names})
    verb = "has" if len(servers) == 1 else "have"
    return f"{' and '.join(servers)} {verb} not scanned {', '.join(sorted(waiting))} yet"


def _server_badge_note(badged: Dict[str, int], dry_run: bool = False) -> str:
    """"badged 2 episode cards on the image the server has" for a job's closing message, "would
    badge" for a dry run; "" when none were."""
    parts = [f"{count:,} {noun}{'' if count == 1 else 's'}"
             for noun, count in (("poster", int(badged.get("posters", 0))), ("episode card", int(badged.get("cards", 0)))) if count]
    return f"{'would badge' if dry_run else 'badged'} {' and '.join(parts)} on the image the server has" if parts else ""


def _badge_server_images(
    db: Session, job: Any, job_id: int, service: Any, parsed_payload: Dict[str, Any], media_type: Any, item: str,
    attempts: int, delay_seconds: int, wait_for_servers: bool = True, episodes_only: bool = False,
    search_again: bool = True, dry_run: bool = False,
) -> Dict[str, int]:
    """The last step of a webhook or a single upload. What its title has no Posterflow file for gets
    its badge on the image the server has, when Overlays is set to badge those
    (AssetUploadService.badge_target_server_images).
    An imported episode a server has not scanned in yet is waited for, as its card would be, and so
    is a server that does not have the title ready, unless the uploads waited for it already.
    episodes_only: the imported episodes alone, for a job that leaves the posters be.
    search_again: off for a job whose upload search is still whole (a single upload, which never retries).
    dry_run: nothing is sent; the counts are what would be badged.
    Returns the posters and cards badged. Never fails the job."""
    badged = {"posters": 0, "cards": 0}
    badge = getattr(service, "badge_target_server_images", None)
    wanted = getattr(service, "badges_the_rest", None)
    try:
        if not callable(badge) or not callable(wanted) or not wanted():
            return badged
    except Exception as e:
        log_warning(LogTags.UPLOADER, f"Could not tell whether the servers' own images are to be badged: {e}")
        return badged
    for attempt in range(1, max(1, int(attempts)) + 1):
        # Every server again: an upload retry may have narrowed the last search to the servers it waited for
        service.quiet_targeted_logging = True
        try:
            if search_again:
                service.prepare_webhook_context(
                    tmdb_id=parsed_payload.get("tmdb_id"),
                    tvdb_id=parsed_payload.get("tvdb_id"),
                    imdb_id=parsed_payload.get("imdb_id"),
                    title=parsed_payload.get("title"),
                    year=parsed_payload.get("year"),
                    media_type=media_type,
                    allow_full_fallback=False,
                    arr_instance=parsed_payload.get("arr_instance"),
                )
            outcome = badge(
                media_type=str(media_type or ""),
                title=str(parsed_payload.get("title") or "").strip(),
                year=parsed_payload.get("year"),
                season_number=parsed_payload.get("season_number") if isinstance(parsed_payload.get("season_number"), int) else None,
                tmdb_id=parsed_payload.get("tmdb_id"),
                tvdb_id=parsed_payload.get("tvdb_id"),
                imdb_id=parsed_payload.get("imdb_id"),
                imported_episodes=parsed_payload.get("imported_episodes") or [],
                episodes_only=episodes_only,
                dry_run=dry_run,
            )
        except JobCancelled:
            raise
        except Exception as e:
            log_warning(LogTags.UPLOADER, f"Could not badge the image the server has for {item}: {e}")
            break
        finally:
            service.quiet_targeted_logging = False
        for kind in badged:
            badged[kind] += int(outcome.get(kind, 0) or 0)
        episodes = outcome.get("waiting") or {}
        servers = _webhook_pending_servers(service) if wait_for_servers else []
        if not episodes and not servers:
            break
        waiting_on = _cards_waiting_text(episodes) if episodes else f"{', '.join(servers)} {'does' if len(servers) == 1 else 'do'} not have {item} ready yet"
        if attempt >= attempts:
            log_warning(
                LogTags.UPLOADER,
                f"{waiting_on}; the next full upload run badges the image that server has",
                media_type=media_type,
                title=parsed_payload.get("title"),
            )
            break
        log_info(
            LogTags.UPLOADER,
            f"{waiting_on}, so the badge on the image it has waits; checking again in {delay_seconds}s (attempt {attempt} of {attempts})",
            media_type=media_type,
            title=parsed_payload.get("title"),
        )
        update_job_state(db, job, message=f"Waiting to badge the server's own image: {waiting_on}")
        for _ in range(int(delay_seconds)):
            check_cancelled(job_id)
            time.sleep(1)
    note = _server_badge_note(badged, dry_run)
    if note:
        log_info(LogTags.UPLOADER, f"{item}: {note} (no Posterflow file for {'it' if sum(badged.values()) == 1 else 'them'})",
                 media_type=media_type, title=parsed_payload.get("title"))
    return badged


def _format_year_discrepancy_text(year_discrepancies: list) -> str:
    """Human-readable summary of ID-matched uploads whose on-disk asset folder year
    disagrees with the server item year. Returns '' when there are none."""
    if not year_discrepancies:
        return ""
    if len(year_discrepancies) == 1:
        disc = year_discrepancies[0]
        return (
            f"{disc.get('title')}: server year {disc.get('plex_year')} differs from "
            f"asset folder year {disc.get('folder_year')}; matched by ID and uploaded anyway"
        )
    titles = ", ".join(str(d.get("title")) for d in year_discrepancies[:3])
    more = f" (+{len(year_discrepancies) - 3} more)" if len(year_discrepancies) > 3 else ""
    return (
        f"{len(year_discrepancies)} item(s) matched by ID despite a server vs asset folder "
        f"year mismatch: {titles}{more}"
    )


def _accumulate_artwork_stats(aggregated: Dict[str, Any], target_stats: Dict[str, Any]) -> None:
    """Sum one webhook target's artwork stats into the run aggregate. Artwork is a nested dict,
    so the flat-int key loop that aggregates the other stats can't pick it up."""
    art = target_stats.get("artwork") if isinstance(target_stats.get("artwork"), dict) else {}
    if not art:
        return
    aggregated["scanned"] += int(art.get("scanned", 0))
    aggregated["uploaded"] += int(art.get("uploaded", 0))
    for bucket in ("uploaded_files", "already_current", "matched", "awaiting_plex", "errors"):
        aggregated[bucket] = int(aggregated.get(bucket, 0)) + int(art.get(bucket, 0))
    by_type = art.get("by_type") if isinstance(art.get("by_type"), dict) else {}
    for atype, count in by_type.items():
        aggregated["by_type"][atype] = int(aggregated["by_type"].get(atype, 0)) + int(count or 0)


def _no_poster_reason(item: str, rename_summary: Any = None, *, drives_searched: bool = True) -> str:
    """Why a webhook had no poster to upload, from what the pre-upload steps actually found."""
    summary = rename_summary if isinstance(rename_summary, dict) else {}
    rename = summary.get("rename") if isinstance(summary.get("rename"), dict) else {}
    if not drives_searched:
        return (
            f"No poster for {item} is placed yet. Your drives were not searched because "
            "'Rename posters before upload' is off for webhooks."
        )
    if summary.get("source_error"):
        return f"Your drives could not be searched for {item}. {summary['source_error']}"
    if rename.get("error"):
        return f"The rename step failed for {item}, so no poster was placed. {rename['error']}"
    if int(rename.get("matched", 0) or 0) > 0:
        return f"A poster for {item} was found in your drives but was not placed. The Asset Upload log has the details."
    return f"Your drives have no poster for {item} yet. A later run uploads it once one is added."


def _complete_no_local_assets_warning(
    db: Session,
    job: Job,
    job_id: int,
    media_type: str | None,
    title: str | None,
    season_number: int | None,
    reason: str,
    badged: str = "",
) -> None:
    _increment_webhook_stat(db, "skipped_no_asset")

    update_job_state(
        db,
        job,
        status=JOB_STATUS_COMPLETED,
        progress=100,
        message=format_complete_message("Webhook skipped (no local assets)", f"{reason} {badged[:1].upper()}{badged[1:]}." if badged else reason),
        completed_at=datetime.now(timezone.utc),
    )

    log_warning(
        LogTags.UPLOADER,
        f"Nothing uploaded: {reason}",
        media_type=media_type,
        title=title,
        season_number=season_number,
    )

    send_notification(
        db,
        feature_key="asset_upload",
        event_type="info",
        title="Asset Upload Skipped",
        description=reason,
        fields=[
            {"name": "Media", "value": str(media_type or "unknown").title(), "inline": True},
            {"name": "Title", "value": str(title or "unknown"), "inline": True},
            {"name": "Job ID", "value": str(job_id), "inline": True},
        ],
        color=0xFFB74D,
    )

    log_section_end(LogTags.UPLOADER, "Webhook Upload Complete")


def _build_destination_presence_checks(
    webhook_targets: list[Dict[str, Any]],
    service: AssetUploadService,
    media_type: str | None,
    title: str | None,
    parsed_payload: Dict[str, Any],
) -> list[Dict[str, Any]]:
    checks: list[Dict[str, Any]] = []
    for target in webhook_targets:
        target_season_number = target.get("season_number")
        exists_in_destination = _has_destination_assets_for_target(
            service, media_type, title, parsed_payload, target_season_number
        )
        checks.append(
            {
                "season_number": target_season_number,
                "label": target.get("label") or "target",
                "exists": exists_in_destination,
            }
        )
    return checks


def _missing_target_labels(checks: list[Dict[str, Any]]) -> list[str]:
    labels: list[str] = []
    for check in checks:
        if check.get("exists"):
            continue
        labels.append(str(check.get("label") or "target"))
    return labels


def _merge_carried_stats(
    carried: Dict[str, Any],
    stats: Dict[str, int],
    artwork: Dict[str, Any],
    unmatched: Dict[str, int],
) -> Tuple[Dict[str, int], Dict[str, Any], Dict[str, int]]:
    """A retry that searched only the servers still waiting adds its counts to those of the
    servers an earlier attempt settled. Scanned is the same local set both times; unmatched
    reasons only stand while nothing has matched anywhere."""
    merged = dict(stats)
    for key, value in carried.items():
        if key not in merged or not isinstance(value, int):
            continue
        merged[key] = max(int(value), merged[key]) if key == "scanned" else merged[key] + int(value)
    old_art = carried.get("artwork") if isinstance(carried.get("artwork"), dict) else {}
    merged_art = dict(artwork)
    for key in ("uploaded", "uploaded_files", "already_current", "matched", "awaiting_plex", "errors"):
        merged_art[key] = int(merged_art.get(key, 0)) + int(old_art.get(key, 0) or 0)
    merged_art["scanned"] = max(int(merged_art.get("scanned", 0)), int(old_art.get("scanned", 0) or 0))
    by_type = dict(merged_art.get("by_type") or {})
    for kind, count in (old_art.get("by_type") or {}).items():
        by_type[kind] = int(by_type.get(kind, 0)) + int(count or 0)
    merged_art["by_type"] = by_type
    merged_unmatched = unmatched if not merged.get("matched") else {key: 0 for key in unmatched}
    return merged, merged_art, merged_unmatched


def _found_servers_text(service: Any) -> str:
    """"Plex 'name' / Movies, Jellyfin 'name' / Movies" where the item was found; a plain
    fallback for services that don't track it."""
    getter = getattr(service, "webhook_found_servers", None)
    try:
        found = [str(entry) for entry in (getter() if callable(getter) else []) if str(entry or "").strip()]
    except Exception:
        found = []
    if not found:
        return "Every matched server already has"
    return f"{', '.join(found)} already {'has' if len(found) == 1 else 'have'}"


def _webhook_pending_servers(service: Any) -> list[str]:
    """Scoped servers the targeted index found no item on; [] for services that don't track it."""
    getter = getattr(service, "webhook_pending_servers", None)
    try:
        pending = getter() if callable(getter) else []
    except Exception:
        return []
    return [str(entry) for entry in pending if str(entry or "").strip()]


def _webhook_loading_servers(service: Any) -> list[str]:
    """The pending servers that have the item but are still loading its details; [] for services that don't track it."""
    getter = getattr(service, "webhook_loading_servers", None)
    try:
        loading = getter() if callable(getter) else []
    except Exception:
        return []
    return [str(entry) for entry in loading or [] if str(entry or "").strip()]


def _unanswered_servers(service: Any) -> list[str]:
    """Servers the last index build got no answer from, as "Plex 'name'"; [] for services that don't track it."""
    getter = getattr(service, "unanswered_servers", None)
    try:
        unanswered = getter() if callable(getter) else []
    except Exception:
        return []
    return [str(entry) for entry in unanswered or [] if str(entry or "").strip()]


def _did_not_answer_note(servers: Any) -> str:
    """"; Plex 'name' did not answer" for a job's closing message; "" when every server answered."""
    names = ", ".join(str(server) for server in servers) if isinstance(servers, list) else ""
    return f"; {names} did not answer" if names else ""


def _webhook_wait_text(service: Any, pending_servers: list[str], item: str) -> str:
    """What a waiting line says the pending servers still owe: scanning the item in, loading its details, or an answer."""
    loading = [server for server in _webhook_loading_servers(service) if server in pending_servers]
    unanswered = [server for server in _unanswered_servers(service) if server in pending_servers]
    scanning = [server for server in pending_servers if server not in loading and server not in unanswered]
    parts = []
    if scanning:
        parts.append(f"{', '.join(scanning)} to scan {item}")
    if loading:
        parts.append(f"{', '.join(loading)} to finish loading {'it' if scanning else item}")
    if unanswered:
        parts.append(f"{', '.join(unanswered)} to answer")
    return " and ".join(parts)


def _looking_text(seconds: int) -> str:
    """"looking every 5s, for up to 30s": how a retry's wait goes, as _wait_for_a_server runs it."""
    every = min(PLEX_WEBHOOK_SETTLE_POLL_SECONDS, seconds)
    return f"looking every {every}s, for up to {seconds}s" if every < seconds else f"looking again in {seconds}s"


def _wait_until_a_server_is_ready(
    db: Session, job: Any, job_id: int, service: Any, parsed_payload: Dict[str, Any], media_type: Any, item: str,
) -> None:
    """Hold a webhook job until a media server has the title ready: listed, done loading, and on
    the imported file. Looks every few seconds and stops waiting PLEX_WEBHOOK_SETTLE_SECONDS after
    the webhook arrived; the job's own retries take over from there."""
    if PLEX_WEBHOOK_SETTLE_SECONDS <= 0:
        return
    found = getattr(service, "webhook_found_servers", None)
    if not callable(found):
        return
    said = None
    service.quiet_targeted_logging = True
    try:
        while True:
            if parsed_payload.pop("_plex_ids_pending", False):
                _resolve_plex_webhook_ids(db, parsed_payload)
            error = service.prepare_webhook_context(
                tmdb_id=parsed_payload.get("tmdb_id"),
                tvdb_id=parsed_payload.get("tvdb_id"),
                imdb_id=parsed_payload.get("imdb_id"),
                title=parsed_payload.get("title"),
                year=parsed_payload.get("year"),
                media_type=media_type,
                allow_full_fallback=False,
                arr_instance=parsed_payload.get("arr_instance"),
            )
            if error or found():
                return
            left = _webhook_settle_wait_seconds(job, PLEX_WEBHOOK_SETTLE_SECONDS)
            if left <= 0:
                return
            pending = _webhook_pending_servers(service)
            waiting_for = _webhook_wait_text(service, pending, item) if pending else f"a media server to list {item}"
            if waiting_for != said:
                said = waiting_for
                log_info(LogTags.UPLOADER, f"Waiting for {waiting_for}; looking every {PLEX_WEBHOOK_SETTLE_POLL_SECONDS}s, for up to {left}s")
                update_job_state(db, job, message=f"Waiting for {waiting_for}")
            for _ in range(min(PLEX_WEBHOOK_SETTLE_POLL_SECONDS, left)):
                check_cancelled(job_id)
                time.sleep(1)
    finally:
        service.quiet_targeted_logging = False


def _wait_for_a_server(
    job_id: int, service: Any, parsed_payload: Dict[str, Any], media_type: Any, seconds: int, only_instances: Optional[List[str]] = None,
) -> None:
    """A retry's wait for servers that do not have the title ready yet: up to `seconds`, looking
    every few seconds and ending as soon as one of them does."""
    found = getattr(service, "webhook_found_servers", None)
    waited = 0
    while waited < seconds:
        step = min(PLEX_WEBHOOK_SETTLE_POLL_SECONDS, seconds - waited)
        for _ in range(int(step)):
            check_cancelled(job_id)
            time.sleep(1)
        waited += step
        if waited >= seconds or not callable(found):
            return
        service.quiet_targeted_logging = True
        try:
            error = service.prepare_webhook_context(
                only_instances=only_instances or None,
                tmdb_id=parsed_payload.get("tmdb_id"),
                tvdb_id=parsed_payload.get("tvdb_id"),
                imdb_id=parsed_payload.get("imdb_id"),
                title=parsed_payload.get("title"),
                year=parsed_payload.get("year"),
                media_type=media_type,
                allow_full_fallback=False,
                arr_instance=parsed_payload.get("arr_instance"),
            )
        finally:
            service.quiet_targeted_logging = False
        if not error and found():
            return


def _uploaded_text(posters: int, artwork: int) -> str:
    """"1 poster and 3 artwork images uploaded", for a pass's line."""
    parts = [f"{count:,} {noun}{'' if count == 1 else 's'}" for count, noun in ((posters, "poster"), (artwork, "artwork image")) if count]
    return " and ".join(parts) + " uploaded"


def _webhook_edition_pending(service: Any) -> str:
    """Servers still missing the expected edition; '' for services that don't track it."""
    getter = getattr(service, "webhook_edition_pending", None)
    try:
        return str(getter() or "") if callable(getter) else ""
    except Exception:
        return ""


def _webhook_completion_message(
    title: str | None,
    match_detail: str,
    uploaded_count: int,
    missing_targets: list[str],
    pending_servers: list[str] | None = None,
    loading_servers: list[str] | None = None,
    unanswered_servers: list[str] | None = None,
    badged: str = "",
) -> str:
    missing = ", ".join(missing_targets)
    not_scanned = [
        server for server in pending_servers or []
        if server not in (loading_servers or []) and server not in (unanswered_servers or [])
    ]
    pending = (f"; {', '.join(not_scanned)} not scanned yet" if not_scanned else "") + (
        f"; {', '.join(loading_servers)} still loading it" if loading_servers else ""
    ) + _did_not_answer_note(unanswered_servers) + (f"; {badged}" if badged else "")
    if uploaded_count > 0:
        note = f"; no local poster for {missing}" if missing else ""
        return format_complete_message("Webhook upload", f"{title} — {match_detail}{note}{pending}")
    if missing:
        return format_complete_message(
            "Webhook skipped (no local poster)",
            f"{title} — {missing} not found in drive priority; {match_detail}{pending}",
        )
    return format_complete_message("Webhook matched an item but performed no upload", f"{title} — {match_detail}{pending}")


def _handle_radarr_upgrade_edition_check(
    service: AssetUploadService,
    parsed_payload: Dict[str, Any],
    media_type: str,
    title: str,
) -> None:
    """For Radarr upgrade events, check if the file path signals an edition change and clear the
    upload cache if so, ensuring the pre-gate subsequently returns False and the upload runs.

    Handles two edition-change scenarios:
      - No edition → edition: new file has {edition-*} token not yet in cache → clear cache.
      - Edition → no edition: new file has no {edition-*} token but cache has prior real editions
        → edition was removed; Plex creates a new no-edition item that needs a poster → clear cache.

    A quality-only upgrade (no prior edition, no new edition) leaves the cache untouched.

    Uses only local DB data — no Plex API calls — so there is no timing dependency on Plex
    having rescanned the new file.
    """
    movie_file_path = str(parsed_payload.get("movie_file_path") or "")
    edition_hint = _extract_edition_from_radarr_path(movie_file_path)

    replaced = [str(path) for path in (parsed_payload.get("replaced_movie_files") or []) if path]
    if replaced:
        # Radarr named the file it replaced, so the change is read from this instance's own two
        # files. The upload record cannot say: it also covers the title's cuts in other libraries.
        old_editions = sorted({_extract_edition_from_radarr_path(path) or "" for path in replaced})
        if {edition.strip().lower() for edition in old_editions} == {(edition_hint or "").strip().lower()}:
            log_debug(
                LogTags.UPLOADER,
                f"Radarr upgrade: the replaced file had the same edition ({edition_hint or 'none'}); upload cache left as it is",
                title=title,
                movie_file_path=movie_file_path or "(not provided)",
            )
            return
        log_info(
            LogTags.UPLOADER,
            f"Radarr upgrade: edition changed from {', '.join(edition or 'none' for edition in old_editions)} "
            f"to {edition_hint or 'none'}; clearing the upload cache to send the images again",
            title=title,
            replaced_editions=old_editions,
            edition_hint=edition_hint,
        )
        removed = service.clear_upload_cache_for_target(
            media_type=media_type,
            title=title,
            year=parsed_payload.get("year"),
            tmdb_id=parsed_payload.get("tmdb_id"),
            tvdb_id=parsed_payload.get("tvdb_id"),
            imdb_id=parsed_payload.get("imdb_id"),
        )
        log_info(LogTags.UPLOADER, "Radarr upgrade: upload cache cleared for re-upload", title=title, removed_entries=removed)
        service.set_expected_edition(edition_hint or AssetUploadService.DEFAULT_EDITION_MOVIE)
        return

    if not edition_hint:
        # No {edition-*} token in the new file path. This is either:
        #   (a) a quality-only upgrade for a non-edition movie — cache is still valid, or
        #   (b) the edition was REMOVED (edition → no-edition) — Plex will create a new
        #       no-edition library item that has no poster yet, so we must clear the cache.
        # Distinguish the two cases by checking whether any real editions are cached.
        cached_editions = service.get_cached_editions_for_target(
            media_type=media_type,
            title=title,
            year=parsed_payload.get("year"),
            tmdb_id=parsed_payload.get("tmdb_id"),
            tvdb_id=parsed_payload.get("tvdb_id"),
            imdb_id=parsed_payload.get("imdb_id"),
        )
        real_cached_editions = {e for e in cached_editions if e != AssetUploadService.DEFAULT_EDITION_MOVIE}

        if not real_cached_editions:
            # Case (a): no prior edition, no new edition — quality-only upgrade.
            log_debug(
                LogTags.UPLOADER,
                "Radarr upgrade: no edition token in file path and no prior editions cached — skipping cache check (quality-only upgrade)",
                title=title,
                movie_file_path=movie_file_path or "(not provided)",
            )
            return

        # Case (b): prior editions found but new file has no edition — edition was removed.
        # Plex will create a new no-edition entry; clear the cache to force a re-upload.
        log_info(
            LogTags.UPLOADER,
            f"Radarr upgrade: no edition in new file path but prior editions cached {sorted(real_cached_editions)} — edition removed, clearing cache to force re-upload",
            title=title,
            cached_editions=sorted(real_cached_editions),
        )
        removed = service.clear_upload_cache_for_target(
            media_type=media_type,
            title=title,
            year=parsed_payload.get("year"),
            tmdb_id=parsed_payload.get("tmdb_id"),
            tvdb_id=parsed_payload.get("tvdb_id"),
            imdb_id=parsed_payload.get("imdb_id"),
        )
        log_info(
            LogTags.UPLOADER,
            "Radarr upgrade: upload cache cleared due to edition removal",
            title=title,
            removed_entries=removed,
        )
        service.set_expected_edition(AssetUploadService.DEFAULT_EDITION_MOVIE)
        return

    cached_editions = service.get_cached_editions_for_target(
        media_type=media_type,
        title=title,
        year=parsed_payload.get("year"),
        tmdb_id=parsed_payload.get("tmdb_id"),
        tvdb_id=parsed_payload.get("tvdb_id"),
        imdb_id=parsed_payload.get("imdb_id"),
    )
    if edition_hint in cached_editions:
        log_debug(
            LogTags.UPLOADER,
            "Radarr upgrade: edition already cached — no cache invalidation needed",
            title=title,
            edition=edition_hint,
        )
        return

    log_info(
        LogTags.UPLOADER,
        f"Radarr upgrade: new edition '{edition_hint}' not in upload cache — clearing to force re-upload",
        title=title,
        edition_hint=edition_hint,
        cached_editions=sorted(cached_editions),
    )

    removed = service.clear_upload_cache_for_target(
        media_type=media_type,
        title=title,
        year=parsed_payload.get("year"),
        tmdb_id=parsed_payload.get("tmdb_id"),
        tvdb_id=parsed_payload.get("tvdb_id"),
        imdb_id=parsed_payload.get("imdb_id"),
    )
    log_info(
        LogTags.UPLOADER,
        "Radarr upgrade: upload cache cleared for re-upload",
        title=title,
        removed_entries=removed,
    )
    service.set_expected_edition(edition_hint)


def _run_late_episodes(
    db: Session, job: Any, job_id: int, service: Any, parsed_payload: Dict[str, Any], *, item: str,
    attempts: int, delay_seconds: int, remove_overlay_label: bool, rename_then_upload: bool, include_cards: bool,
) -> None:
    """A job for more episodes of a season a webhook job has just handled: their cards go up and
    each one's own image gets its badge. The season's and the show's posters are not looked at."""
    title = parsed_payload.get("title")
    season_number = parsed_payload.get("season_number") if isinstance(parsed_payload.get("season_number"), int) else None
    episodes = [(int(pair[0]), int(pair[1])) for pair in parsed_payload.get("imported_episodes") or []]
    names = _episode_names(episodes)
    ids = dict(tmdb_id=parsed_payload.get("tmdb_id"), tvdb_id=parsed_payload.get("tvdb_id"), imdb_id=parsed_payload.get("imdb_id"))

    cards_sent, attempt = 0, 1
    waiting: Dict[str, list[str]] = {}
    if include_cards and rename_then_upload and _place_webhook_cards(db, service, parsed_payload):
        service.invalidate_local_assets_cache()
    if include_cards and _has_destination_cards_for_target(service, title, parsed_payload, season_number):
        for attempt in range(1, attempts + 1):
            if attempt > 1:
                service.prepare_webhook_context(
                    title=title, year=parsed_payload.get("year"), media_type="show", allow_full_fallback=False,
                    arr_instance=parsed_payload.get("arr_instance"), **ids,
                )
            result = service.run_single_upload(
                media_type="show", title=title, year=parsed_payload.get("year"), season_number=season_number, dry_run=False,
                remove_overlay_label=remove_overlay_label, include_cards=True, only_episodes=episodes, **ids,
            )
            if result.get("success", False):
                artwork = result.get("stats", {}).get("artwork")
                cards_sent += int(artwork.get("uploaded_files", 0)) if isinstance(artwork, dict) else 0
                waiting = _imported_cards_waiting(service, title, parsed_payload)
                if not waiting:
                    break
                waiting_on = _cards_waiting_text(waiting)
            elif attempt >= attempts:
                raise Exception(str(result.get("error") or "Webhook upload failed"))
            else:
                waiting_on = f"The episode cards could not be sent ({result.get('error') or 'no reason given'})"
            if attempt >= attempts:
                log_warning(LogTags.UPLOADER, f"{waiting_on}; the next full upload run sends the card", media_type="show", title=title)
                break
            log_info(
                LogTags.UPLOADER,
                f"{waiting_on}, so the episode card waits; checking again in {delay_seconds}s (attempt {attempt} of {attempts})",
                media_type="show",
                title=title,
            )
            update_job_state(db, job, message=f"Waiting to send an episode card: {waiting_on}")
            for _ in range(int(delay_seconds)):
                check_cancelled(job_id)
                time.sleep(1)

    badged = _badge_server_images(
        db, job, job_id, service, parsed_payload, "show", f"{item} {names}", max(1, attempts - attempt + 1), delay_seconds,
        wait_for_servers=False, episodes_only=True,
    )

    cards_text = f"{cards_sent:,} episode card{'' if cards_sent == 1 else 's'}"
    done = [text for text in (f"uploaded {cards_text}" if cards_sent else "", _server_badge_note(badged)) if text]
    update_job_state(
        db,
        job,
        status=JOB_STATUS_COMPLETED,
        progress=100,
        message=format_complete_message("Webhook episodes", f"{title} {names}: {'; '.join(done) if done else 'nothing new to send or badge'}"),
        completed_at=datetime.now(timezone.utc),
    )
    _finish_overlays(service)  # the overlay summary reads inside the section, before its end line
    log_success(LogTags.UPLOADER, f"Webhook finished for {item} {names}", media_type="show", title=title, season_number=season_number)
    if cards_sent:
        season_text = f" Season {season_number:02d}" if season_number is not None else ""
        send_notification(
            db,
            feature_key="asset_upload",
            event_type="success",
            title="Asset Upload",
            description=f"Uploaded episode cards: {title}{season_text}",
            fields=[
                {"name": "Media", "value": "Series", "inline": True},
                {"name": "Title", "value": str(title), "inline": True},
                {"name": "Uploaded", "value": cards_text, "inline": True},
            ],
            color=0x4CAF50,
        )
    log_section_end(LogTags.UPLOADER, "Webhook Upload Complete")


def _queue_late_episodes(db: Session, parsed_payload: Dict[str, Any], *, settled: bool, stopped: bool, job_args: Tuple[Any, ...]) -> None:
    """The end of a webhook job: its season is free again, and the episodes handed to it too late
    for its own passes get a job of their own. A stopped job lets them go. Never fails the job."""
    follow: Optional[Dict[str, Any]] = None
    try:
        follow = _close_webhook_season(db, parsed_payload, settled=settled, chain=not stopped)
        if follow is None:
            return
        names = _episode_names(follow["imported_episodes"])
        next_job = create_job(db, job_type=JOB_TYPE_ASSET_UPLOAD_WEBHOOK, message=f"Queued webhook upload for {parsed_payload.get('title')} {names}")
        _webhook_season_job(db, follow, next_job.id)
        log_info(
            LogTags.UPLOADER,
            f"{names} came in while this job ran; job {next_job.id} takes {'it' if len(follow['imported_episodes']) == 1 else 'them'}",
            title=parsed_payload.get("title"),
        )
        job_queue.submit(run_plex_webhook_background_job, next_job.id, next_job.id, follow, *job_args, db=db)
    except Exception as e:
        log_error(LogTags.UPLOADER, f"Could not queue a job for the episodes that came in while this one ran: {e}")
        if follow is not None:
            db.rollback()
            _close_webhook_season(db, follow, chain=False)


def run_plex_webhook_background_job(
    job_id: int,
    parsed_payload: Dict[str, Any],
    remove_overlay_label: bool = False,
    rename_then_upload: bool = False,
    retry_attempts: int = PLEX_WEBHOOK_RETRY_ATTEMPTS,
    retry_delay_seconds: int = PLEX_WEBHOOK_RETRY_DELAY_SECONDS,
) -> None:
    title: str | None = None
    media_type: str | None = None
    season_number: int | None = None

    with _upload_job(
        job_id,
        _WEBHOOK_UPLOAD,
        failure_fields=lambda: [
            {"name": "Media", "value": str(media_type or "unknown"), "inline": True},
            {"name": "Title", "value": str(title or "unknown"), "inline": True},
        ],
        at_end=lambda db, settled, stopped: _queue_late_episodes(
            db, parsed_payload, settled=settled, stopped=stopped,
            job_args=(remove_overlay_label, rename_then_upload, retry_attempts, retry_delay_seconds),
        ),
    ) as run:
        db = run.db
        job = run.find_job()
        if not job:
            return

        title = parsed_payload.get("title")
        media_type = parsed_payload.get("media_type")
        season_number = parsed_payload.get("season_number")
        year_label = f" ({int(parsed_payload.get('year'))})" if isinstance(parsed_payload.get("year"), int) else ""
        season_label = f" S{int(season_number):02d}" if isinstance(season_number, int) else ""
        season_text = f" Season {int(season_number):02d}" if isinstance(season_number, int) else ""
        item_label = f"{title}{year_label}{season_text}"

        run.start(format_start_message("webhook upload", qualifier=f"for {media_type}: {title}{year_label}"), progress=5)
        source_name = {"radarr": "Radarr", "sonarr": "Sonarr", "plex": "Plex", "jellyfin": "Jellyfin", "tofa": "Tofa"}.get(
            str(parsed_payload.get("source") or "").lower(), str(parsed_payload.get("source") or "Webhook").title()
        )
        sender = f"{source_name} '{parsed_payload.get('arr_instance')}'" if parsed_payload.get("arr_instance") else source_name
        upgrade_note = ", an upgrade" if parsed_payload.get("is_upgrade") else ""
        log_info(
            LogTags.UPLOADER,
            f"{sender} sent {title}{year_label}{season_label}{upgrade_note}",
            media_type=media_type,
            title=title,
            year=parsed_payload.get("year"),
            season_number=season_number,
            tmdb_id=parsed_payload.get("tmdb_id"),
            tvdb_id=parsed_payload.get("tvdb_id"),
            imdb_id=parsed_payload.get("imdb_id"),
            event_type=parsed_payload.get("event_type"),
            source=parsed_payload.get("source"),
        )
        if media_type == "show" and parsed_payload.get("episodes_only"):
            log_info(
                LogTags.UPLOADER,
                f"A webhook job has just handled this season's posters, so this one looks only at "
                f"{_episode_names(parsed_payload.get('imported_episodes') or [])}",
                media_type=media_type,
                title=title,
            )

        imported = [path for path in [str(parsed_payload.get("movie_file_path") or "").strip(), *(parsed_payload.get("episode_files") or [])] if path]
        replaced = [*(parsed_payload.get("replaced_movie_files") or []), *(parsed_payload.get("replaced_episode_files") or [])]
        if len(imported) > 1:
            imported_text = f", imported {len(imported)} files: {_quoted_file_names(imported)}"
        else:
            imported_text = f", imported file {_quoted_file_names(imported)}" if imported else ", no imported file named"
        log_debug(
            LogTags.UPLOADER,
            f"Event '{parsed_payload.get('event_type') or 'unknown'}'{imported_text}"
            + (f", replaced {_quoted_file_names(replaced)}" if replaced else ""),
        )

        service = run.service = AssetUploadService(db, upload_delay_ms=_get_webhook_upload_delay_ms(db))
        service.quiet_scan_logging = True  # the placed-folder scan matters for full runs, not one item
        service.set_arr_instance_scope(parsed_payload.get("arr_instance"))
        # Jellyfin recreates a movie item when the file is renamed; an item on the old file is not a target
        if parsed_payload.get("source") == "radarr" and parsed_payload.get("movie_file_path"):
            service.set_expected_movie_file(parsed_payload.get("movie_file_path"))
        webhook_include_artwork = _is_webhook_artwork_enabled(db)
        webhook_include_cards = _is_webhook_cards_enabled(db)

        # Media-server events may carry only a rating key; resolve external ids first
        if parsed_payload.get("source") == "plex":
            resolve_error = _resolve_plex_webhook_ids(db, parsed_payload)
        elif parsed_payload.get("source") == "jellyfin":
            resolve_error = _resolve_jellyfin_webhook_ids(db, parsed_payload)
        elif parsed_payload.get("source") == "tofa":
            resolve_error = _resolve_tofa_webhook_ids(db, parsed_payload)
        else:
            resolve_error = None
        if parsed_payload.pop("_unconfigured_server", False):
            server_label = parsed_payload.get("instance_name") or "an unconfigured media server"
            update_job_state(
                db,
                job,
                status=JOB_STATUS_COMPLETED,
                progress=100,
                message=format_complete_message(
                    "Webhook skipped (unconfigured server)",
                    f"{title} was added on '{server_label}', which is not a configured instance here",
                ),
                completed_at=datetime.now(timezone.utc),
            )
            log_info(
                LogTags.UPLOADER,
                f"Webhook event came from '{server_label}', which is not a configured instance — skipping",
                media_type=media_type,
                title=title,
            )
            log_section_end(LogTags.UPLOADER, "Webhook Upload Complete")
            return
        if resolve_error:
            raise Exception(resolve_error)

        # For Radarr upgrade events, use the movieFile path to detect edition changes without
        # relying on Plex scan state (which may lag behind the actual file import).
        if parsed_payload.get("source") == "radarr" and parsed_payload.get("is_upgrade"):
            _handle_radarr_upgrade_edition_check(service, parsed_payload, media_type, title)

        # Build a targeted Plex index scoped to this item (GUID search) rather than
        # scanning the full library.
        id_summary = ", ".join(
            f"{label} {value}"
            for label, value in (
                ("tmdb", parsed_payload.get("tmdb_id")),
                ("tvdb", parsed_payload.get("tvdb_id")),
                ("imdb", parsed_payload.get("imdb_id")),
            )
            if value
        )
        log_info(
            LogTags.UPLOADER,
            f"Looking for {title}{year_label} on the media servers ({id_summary or 'by title'})",
            media_type=media_type,
            title=title,
            tmdb_id=parsed_payload.get("tmdb_id"),
            tvdb_id=parsed_payload.get("tvdb_id"),
            imdb_id=parsed_payload.get("imdb_id"),
        )
        _wait_until_a_server_is_ready(db, job, job_id, service, parsed_payload, media_type, f"{title}{year_label}")

        more_episodes = _merge_late_episodes(db, parsed_payload)
        if more_episodes:
            log_info(
                LogTags.UPLOADER,
                f"{sender} sent {_episode_names(more_episodes)} of {title}{year_label} since; this job takes "
                f"{'it' if len(more_episodes) == 1 else 'them'} too",
                media_type=media_type,
                title=title,
            )

        webhook_context_error = service.prepare_webhook_context(
            tmdb_id=parsed_payload.get("tmdb_id"),
            tvdb_id=parsed_payload.get("tvdb_id"),
            imdb_id=parsed_payload.get("imdb_id"),
            title=title,
            year=parsed_payload.get("year"),
            media_type=media_type,
            allow_full_fallback=False,
            arr_instance=parsed_payload.get("arr_instance"),
        )
        if webhook_context_error:
            raise Exception(webhook_context_error)

        attempts = _coerce_webhook_retry_int(
            retry_attempts,
            default=PLEX_WEBHOOK_RETRY_ATTEMPTS,
            minimum=1,
            maximum=PLEX_WEBHOOK_RETRY_ATTEMPTS_MAX,
        )
        delay_seconds = _coerce_webhook_retry_int(
            retry_delay_seconds,
            default=PLEX_WEBHOOK_RETRY_DELAY_SECONDS,
            minimum=1,
            maximum=PLEX_WEBHOOK_RETRY_DELAY_SECONDS_MAX,
        )

        if media_type == "show" and parsed_payload.get("episodes_only"):
            _run_late_episodes(
                db, job, job_id, service, parsed_payload,
                item=f"{title}{year_label}", attempts=attempts, delay_seconds=delay_seconds,
                remove_overlay_label=remove_overlay_label, rename_then_upload=rename_then_upload, include_cards=webhook_include_cards,
            )
            return

        # Before the cache check: a card placed now makes this import's episode a pending upload.
        if media_type == "show" and rename_then_upload and _place_webhook_cards(db, service, parsed_payload):
            service.invalidate_local_assets_cache()

        webhook_targets: list[Dict[str, Any]] = [{"season_number": season_number, "label": str(media_type or "item").lower()}]
        if media_type == "show" and isinstance(season_number, int):
            show_cached = service.is_series_show_poster_cached(
                title=title,
                year=parsed_payload.get("year"),
                tmdb_id=parsed_payload.get("tmdb_id"),
                tvdb_id=parsed_payload.get("tvdb_id"),
                imdb_id=parsed_payload.get("imdb_id"),
            )
            if show_cached:
                webhook_targets = [
                    {"season_number": season_number, "label": f"Season {int(season_number):02d}"},
                ]
                log_info(
                    LogTags.UPLOADER,
                    "Webhook target strategy: show poster cache is present; processing requested season only",
                    media_type=media_type,
                    title=title,
                    season_number=season_number,
                    targets=len(webhook_targets),
                )
            else:
                webhook_targets = [
                    {"season_number": season_number, "label": f"Season {int(season_number):02d}"},
                    {"season_number": None, "label": "show poster", "bootstrap": True},
                ]
                show_poster_status = getattr(service, "_series_show_poster_status", None)
                strategy_detail = {
                    "re_added": "show was removed and re-added on the server (new rating key) — re-applying show poster plus seasons",
                    "not_uploaded": "show poster not yet uploaded — uploading show poster plus seasons",
                    "needs_apply": "show poster needs re-applying — uploading show poster plus seasons",
                }.get(show_poster_status, "show poster needs applying — uploading show poster plus seasons")
                log_info(
                    LogTags.UPLOADER,
                    f"Webhook target strategy: {strategy_detail}",
                    media_type=media_type,
                    title=title,
                    season_number=season_number,
                    targets=len(webhook_targets),
                    reason=show_poster_status or "unknown",
                )

        target_cache_checks: list[Dict[str, Any]] = []
        for target in webhook_targets:
            target_season_number = target.get("season_number")
            cached = service.is_single_target_fully_cached(
                media_type=media_type,
                title=title,
                year=parsed_payload.get("year"),
                season_number=target_season_number,
                tmdb_id=parsed_payload.get("tmdb_id"),
                tvdb_id=parsed_payload.get("tvdb_id"),
                imdb_id=parsed_payload.get("imdb_id"),
                include_artwork=webhook_include_artwork,
                include_cards=webhook_include_cards,
            )
            if not cached and target_season_number is not None and getattr(service, "_single_target_reason", None) == "season_re_added":
                # The server re-added this season under an unchanged show (Jellyfin keys items by
                # folder path). Drop the season's record so the upload pass sends the poster again.
                removed = service.clear_upload_cache_for_target(
                    media_type=media_type,
                    title=title,
                    year=parsed_payload.get("year"),
                    season_number=target_season_number,
                    tmdb_id=parsed_payload.get("tmdb_id"),
                    tvdb_id=parsed_payload.get("tvdb_id"),
                    imdb_id=parsed_payload.get("imdb_id"),
                )
                log_info(
                    LogTags.UPLOADER,
                    f"{target.get('label') or 'Season'} of {title} was re-added on the server (new id) — cleared its upload record so the poster goes up again",
                    media_type=media_type,
                    title=title,
                    season_number=target_season_number,
                    removed_entries=removed,
                )
            target_cache_checks.append(
                {
                    "season_number": target_season_number,
                    "label": target.get("label") or "target",
                    "cached": cached,
                }
            )

        if target_cache_checks:
            checks_summary = ", ".join(
                f"{check.get('label')}={'cached' if check.get('cached') else 'uncached'}"
                for check in target_cache_checks
            )
            log_debug(
                LogTags.UPLOADER,
                f"Webhook cache check: {checks_summary}",
                media_type=media_type,
                title=title,
            )

        def badge_the_rest(attempts_left: int, wait_for_servers: bool = True) -> str:
            # What the title has no Posterflow file for; the note goes in the job's closing message.
            return _server_badge_note(_badge_server_images(
                db, job, job_id, service, parsed_payload, media_type, item_label, attempts_left, delay_seconds, wait_for_servers,
            ))

        def complete_without_assets(reason: str, attempts_left: int) -> None:
            badged = badge_the_rest(attempts_left)
            _finish_overlays(service)  # the overlay summary reads inside the section, before its end line
            _complete_no_local_assets_warning(db, job, job_id, media_type, title, season_number, reason, badged=badged)

        pending_servers = _webhook_pending_servers(service)
        all_targets_cached = bool(target_cache_checks) and all(
            bool(check.get("cached", False)) for check in target_cache_checks
        )
        # The card of an episode the server has not scanned yet reads as cached: it is still owed.
        watch_cards = bool(webhook_include_cards and media_type == "show")
        if all_targets_cached and watch_cards and _imported_cards_waiting(service, title, parsed_payload):
            all_targets_cached = False
        if all_targets_cached and pending_servers:
            log_info(
                LogTags.UPLOADER,
                f"{_found_servers_text(service)} the poster for {title}{year_label}; "
                f"still waiting on {', '.join(pending_servers)}",
                media_type=media_type,
                title=title,
                season_number=season_number,
                pending_servers=pending_servers,
            )
        if all_targets_cached and not pending_servers:
            log_info(
                LogTags.UPLOADER,
                f"{_found_servers_text(service)} the poster for {title}{year_label}; nothing to upload",
                media_type=media_type,
                title=title,
                season_number=season_number,
                targets_checked=len(target_cache_checks),
            )
            badged = badge_the_rest(attempts)
            _increment_webhook_stat(db, "skipped_cached")
            update_job_state(
                db,
                job,
                status=JOB_STATUS_COMPLETED,
                progress=100,
                message=format_complete_message(
                    "Webhook skipped (already uploaded)",
                    f"{title} already uploaded for matched libraries" + (f"; {badged}" if badged else ""),
                ),
                completed_at=datetime.now(timezone.utc),
            )
            _finish_overlays(service)  # the overlay summary reads inside the section, before its end line
            log_section_end(LogTags.UPLOADER, "Webhook Upload Complete")
            return

        destination_presence_checks = _build_destination_presence_checks(webhook_targets, service, media_type, title, parsed_payload)

        if destination_presence_checks:
            presence_summary = ", ".join(
                f"{check.get('label')}={'present' if check.get('exists') else 'missing'}"
                for check in destination_presence_checks
            )
            log_debug(
                LogTags.UPLOADER,
                f"Webhook destination asset check: {presence_summary}",
                media_type=media_type,
                title=title,
            )

        # A show with cards and no poster still has something to send, and so does a title with artwork.
        cards_waiting = bool(
            webhook_include_cards and media_type == "show"
            and _has_destination_cards_for_target(service, title, parsed_payload, season_number if isinstance(season_number, int) else None)
        )

        def anything_to_send() -> bool:
            return cards_waiting or any(bool(check.get("exists", False)) for check in destination_presence_checks) or bool(
                webhook_include_artwork and _has_destination_artwork_for_target(service, media_type, title, parsed_payload)
            )

        destination_has_any_target = anything_to_send()
        missing_targets = _missing_target_labels(destination_presence_checks)

        # A new season's poster is never placed before the import (the renamer waits for the
        # Arr to report episodes), so a present show poster must not skip the rename pass
        if missing_targets and rename_then_upload:
            rename_summary = _run_webhook_preupload_rename_pass(
                db, job, parsed_payload, dry_run=False, service=service, artwork=webhook_include_artwork,
            )
            service.invalidate_local_assets_cache()

            rename_info = rename_summary.get("rename", {}) if isinstance(rename_summary, dict) else {}
            rename_matched = int(rename_info.get("matched", 0)) if isinstance(rename_info, dict) else 0
            if rename_matched <= 0 and not destination_has_any_target:
                log_warning(
                    LogTags.UPLOADER,
                    "Webhook skipped upload passes: rename pre-upload found no matching source assets; skipping destination re-check",
                    media_type=media_type,
                    title=title,
                    season_number=season_number,
                    rename_attempted=bool(rename_info.get("attempted", False)) if isinstance(rename_info, dict) else False,
                    rename_matched=rename_matched,
                )
                complete_without_assets(_no_poster_reason(item_label, rename_summary), attempts)
                return

            destination_presence_checks = _build_destination_presence_checks(webhook_targets, service, media_type, title, parsed_payload)

            destination_has_any_target = anything_to_send()
            missing_targets = _missing_target_labels(destination_presence_checks)

            if not destination_has_any_target:
                log_warning(
                    LogTags.UPLOADER,
                    "Webhook skipped upload passes: target posters not present in destination after rename pre-upload",
                    media_type=media_type,
                    title=title,
                    season_number=season_number,
                    rename_attempted=bool(rename_summary.get("rename", {}).get("attempted", False)),
                    rename_matched=int(rename_summary.get("rename", {}).get("matched", 0)),
                )
                complete_without_assets(_no_poster_reason(item_label, rename_summary), attempts)
                return

            if missing_targets:
                log_warning(
                    LogTags.UPLOADER,
                    f"Webhook: no local poster for {', '.join(missing_targets)} after rename pre-upload (none in drive priority); uploading the rest",
                    media_type=media_type,
                    title=title,
                    season_number=season_number,
                    rename_attempted=bool(rename_info.get("attempted", False)) if isinstance(rename_info, dict) else False,
                    rename_matched=rename_matched,
                )

        if not destination_has_any_target and not rename_then_upload:
            log_warning(
                LogTags.UPLOADER,
                "Webhook skipped upload passes: target posters not present in destination and rename pre-upload is disabled",
                media_type=media_type,
                title=title,
                season_number=season_number,
            )
            complete_without_assets(_no_poster_reason(item_label, drives_searched=False), attempts)
            return

        if missing_targets and not rename_then_upload:
            log_warning(
                LogTags.UPLOADER,
                f"Webhook: no local poster for {', '.join(missing_targets)} and rename pre-upload is disabled; uploading the rest",
                media_type=media_type,
                title=title,
                season_number=season_number,
            )

        result = None
        last_uploading_result: Dict[str, Any] | None = None
        saw_retryable_preflight_failure = False
        saw_non_preflight_processing = False
        year_discrepancies: list = []

        def _is_retryable_preflight_error(error_text: str) -> bool:
            normalized = str(error_text or "").strip().lower()
            if not normalized:
                return False
            return (
                normalized == str(AssetUploadService.ERROR_INDEX_BUILD_FAILED).strip().lower()
                or re.search(r"failed to connect to \w+ instance", normalized) is not None  # Plex, Jellyfin or Tofa
            )

        # The show pass takes every season poster and the artwork with it, so it runs alone
        upload_targets = [target for target in webhook_targets if target.get("bootstrap")] or webhook_targets
        retry_only: list[str] = []  # servers still waiting; a retry searches only those
        carried: Optional[Dict[str, Any]] = None  # stats of the servers an earlier attempt settled
        for attempt in range(1, attempts + 1):
            result = None
            if attempt > 1:
                if service.arr_availability_was_incomplete():
                    service.invalidate_arr_availability_cache()

                retry_progress = min(5 + (attempt * 10), 40)
                update_job_state(
                    db,
                    job,
                    status=JOB_STATUS_RUNNING,
                    message=format_start_message(
                        "webhook upload",
                        qualifier=f"(retry {attempt}/{attempts}) for {media_type}: {title}",
                    ),
                    progress=max(int(job.progress or 0), retry_progress),
                )

                waiting_on = _webhook_pending_servers(service) if retry_only else []
                # The waiting line before it and the Found or waiting line after it carry the INFO story
                log_debug(
                    LogTags.UPLOADER,
                    (f"Checking {', '.join(waiting_on)} again for {title}{year_label}" if waiting_on
                     else f"Searching the media servers again for {title}{year_label}")
                    + f" (attempt {attempt} of {attempts})",
                    attempt=attempt,
                    max_attempts=attempts,
                    media_type=media_type,
                    title=title,
                )
                if not retry_only:
                    carried = None
                if parsed_payload.pop("_plex_ids_pending", False):
                    _resolve_plex_webhook_ids(db, parsed_payload)
                retry_context_error = service.prepare_webhook_context(
                    only_instances=retry_only or None,
                    tmdb_id=parsed_payload.get("tmdb_id"),
                    tvdb_id=parsed_payload.get("tvdb_id"),
                    imdb_id=parsed_payload.get("imdb_id"),
                    title=title,
                    year=parsed_payload.get("year"),
                    media_type=media_type,
                    allow_full_fallback=(attempt == attempts),
                    arr_instance=parsed_payload.get("arr_instance"),
                )
                if retry_context_error:
                    log_warning(
                        LogTags.UPLOADER,
                        f"Webhook retry {attempt}/{attempts}: index rebuild failed — '{retry_context_error}'; upload will attempt with empty index",
                        attempt=attempt,
                        max_attempts=attempts,
                        title=title,
                        error=retry_context_error,
                    )

            progress_callback = _upload_progress(
                db, job, job_id, "Webhook upload",
                start=max(45, int(job.progress or 0)), end=90, about=f"{media_type}: {title}{year_label}",
            )

            aggregated_stats: Dict[str, int] = {
                "scanned": 0,
                "matched": 0,
                "uploaded": 0,
                "plex_targets": 0,
                "multi_library_assets": 0,
                "uploaded_files": 0,
                "already_current": 0,
                "awaiting_plex": 0,
                "skipped": 0,
                "errors": 0,
                "plex_seasons_missing": 0,
            }
            # Nested, so they accumulate outside the flat-int loop above.
            aggregated_artwork: Dict[str, Any] = {
                "scanned": 0, "uploaded": 0, "uploaded_files": 0, "already_current": 0, "by_type": {},
            }
            aggregated_unmatched: Dict[str, int] = empty_unmatched_reasons()
            year_discrepancies = []

            for target in upload_targets:
                target_season_number = target.get("season_number")
                target_label = "show poster and seasons" if target.get("bootstrap") else str(target.get("label") or "target")
                pass_label = f"{title}{year_label} ({target_label})"

                target_result = service.run_single_upload(
                    media_type=media_type,
                    title=title,
                    year=parsed_payload.get("year"),
                    season_number=target_season_number,
                    tmdb_id=parsed_payload.get("tmdb_id"),
                    tvdb_id=parsed_payload.get("tvdb_id"),
                    imdb_id=parsed_payload.get("imdb_id"),
                    dry_run=False,
                    remove_overlay_label=remove_overlay_label,
                    include_artwork=webhook_include_artwork,
                    include_cards=webhook_include_cards,
                    progress_callback=progress_callback,
                )

                if not target_result.get("success", False):
                    target_error = str(target_result.get("error", "Webhook upload failed"))
                    if _is_retryable_preflight_error(target_error) and attempt < attempts:
                        saw_retryable_preflight_failure = True
                        log_warning(
                            LogTags.UPLOADER,
                            f"Webhook preflight failed for target; retrying in {delay_seconds}s",
                            attempt=attempt,
                            max_attempts=attempts,
                            title=title,
                            media_type=media_type,
                            target=target_label,
                            season_number=target_season_number,
                            error=target_error,
                        )
                        log_info(
                            LogTags.UPLOADER,
                            "Webhook attempt skipped matching/upload due to server connectivity preflight failure",
                            attempt=attempt,
                            max_attempts=attempts,
                            title=title,
                            media_type=media_type,
                            target=target_label,
                            season_number=target_season_number,
                            preflight_connectivity_failed=True,
                            matching_skipped=True,
                        )
                        time.sleep(delay_seconds)
                        result = {
                            "success": False,
                            "error": target_error,
                            "retry_scheduled": True,
                        }
                        break
                    raise Exception(target_error)

                target_stats = target_result.get("stats", {})
                for disc in target_stats.get("year_discrepancies", []) or []:
                    if disc not in year_discrepancies:
                        year_discrepancies.append(disc)
                saw_non_preflight_processing = True
                uploaded_n = int(target_stats.get("uploaded", 0))
                artwork_n = int((target_stats.get("artwork") or {}).get("uploaded", 0) or 0)
                matched_n = int(target_stats.get("matched", 0))
                seasons_missing_n = int(target_stats.get("plex_seasons_missing", 0))
                # Skip the per-pass line on a no-match pass; the attempt-level summary already reports it.
                if uploaded_n > 0 or artwork_n > 0:
                    pass_outcome = _uploaded_text(uploaded_n, artwork_n)
                elif matched_n > 0 and seasons_missing_n > 0:
                    pass_outcome = "show found, season not scanned on the server yet"
                elif matched_n > 0:
                    pass_outcome = "nothing new to upload"
                else:
                    pass_outcome = None
                if pass_outcome is not None:
                    # "Nothing new" while a server is still pending repeats the waiting line; keep it for DEBUG
                    quiet = uploaded_n == 0 and artwork_n == 0 and matched_n > 0 and seasons_missing_n == 0 and bool(_webhook_pending_servers(service))
                    (log_debug if quiet else log_info)(
                        LogTags.UPLOADER,
                        f"{pass_label}: {pass_outcome}",
                        attempt=attempt,
                        max_attempts=attempts,
                        media_type=media_type,
                        title=title,
                        target=target_label,
                        season_number=target_season_number,
                        scanned=int(target_stats.get("scanned", 0)),
                        matched=matched_n,
                        uploaded=uploaded_n,
                        skipped=int(target_stats.get("skipped", 0)),
                        errors=int(target_stats.get("errors", 0)),
                    )
                for key in aggregated_stats:
                    aggregated_stats[key] += int(target_stats.get(key, 0))
                target_unmatched = target_stats.get("unmatched_reasons", {})
                if isinstance(target_unmatched, dict):
                    for reason in aggregated_unmatched:
                        aggregated_unmatched[reason] += int(target_unmatched.get(reason, 0) or 0)
                _accumulate_artwork_stats(aggregated_artwork, target_stats)

            if result and result.get("retry_scheduled"):
                continue

            if carried is not None:
                aggregated_stats, aggregated_artwork, aggregated_unmatched = _merge_carried_stats(
                    carried, aggregated_stats, aggregated_artwork, aggregated_unmatched
                )
            result = {
                "success": True,
                "stats": {
                    **aggregated_stats,
                    "unmatched_reasons": aggregated_unmatched,
                    "artwork": aggregated_artwork,
                },
            }

            if not result.get("success", False):
                raise Exception(result.get("error", "Webhook upload failed"))

            stats = result.get("stats", {})
            scanned_count = int(stats.get("scanned", 0))
            # Artwork counts in what follows: a show with cards and no poster still matched and uploaded.
            matched_count = int(stats.get("matched", 0)) + int(aggregated_artwork.get("matched", 0))
            uploaded_count = int(stats.get("uploaded", 0)) + int(aggregated_artwork.get("uploaded", 0))

            if scanned_count == 0 and int(aggregated_artwork.get("scanned", 0)) == 0:
                log_warning(
                    LogTags.UPLOADER,
                    "Webhook skipped: no local assets found for target after pre-upload steps",
                    attempt=attempt,
                    max_attempts=attempts,
                    title=title,
                    media_type=media_type,
                    season_number=season_number,
                )
                complete_without_assets(f"No placed poster for {item_label} was found, so nothing was uploaded.", attempts - attempt + 1)
                return

            # One server done is not the job done: keep retrying while a scoped server
            # (Jellyfin behind Plex, or the reverse) has not scanned the item yet.
            pending_servers = _webhook_pending_servers(service)
            if (uploaded_count > 0 or matched_count > 0) and pending_servers and attempt < attempts:
                if uploaded_count > 0:
                    last_uploading_result = result
                # The servers that had the item are done; the next attempt asks only the others.
                pending_instances = getattr(service, "webhook_pending_instances", None)
                retry_only = list(pending_instances()) if callable(pending_instances) else []
                carried = result["stats"] if retry_only else None
                log_info(
                    LogTags.UPLOADER,
                    f"Waiting for {_webhook_wait_text(service, pending_servers, f'{title}{year_label}')}; "
                    f"{_looking_text(delay_seconds)} (attempt {attempt} of {attempts})",
                    attempt=attempt,
                    max_attempts=attempts,
                    title=title,
                    media_type=media_type,
                    season_number=season_number,
                    matched=matched_count,
                    uploaded=uploaded_count,
                    pending_servers=pending_servers,
                )
                _wait_for_a_server(job_id, service, parsed_payload, media_type, delay_seconds, retry_only)
                continue

            retry_only, carried = [], None
            # An edition upgrade waits for the edition-aware server to scan the new item in,
            # even when another server has already taken the poster.
            edition_pending_on = _webhook_edition_pending(service)
            if edition_pending_on and attempt < attempts:
                if uploaded_count > 0:
                    last_uploading_result = result
                log_info(
                    LogTags.UPLOADER,
                    f"Waiting {delay_seconds}s for {edition_pending_on} to scan the new edition of {title}{year_label} "
                    f"(attempt {attempt} of {attempts})",
                    attempt=attempt,
                    max_attempts=attempts,
                    title=title,
                    media_type=media_type,
                    season_number=season_number,
                    uploaded=uploaded_count,
                    edition_pending_on=edition_pending_on,
                )
                time.sleep(delay_seconds)
                continue

            # An imported episode the server has not scanned in yet: its card waits for it.
            cards_waiting_on = _imported_cards_waiting(service, title, parsed_payload) if watch_cards else {}
            if cards_waiting_on and matched_count > 0 and attempt < attempts:
                if uploaded_count > 0:
                    last_uploading_result = result
                log_info(
                    LogTags.UPLOADER,
                    f"Found {title}{year_label} but {_cards_waiting_text(cards_waiting_on)}, "
                    f"so the episode card waits; checking again in {delay_seconds}s (attempt {attempt} of {attempts})",
                    attempt=attempt,
                    max_attempts=attempts,
                    title=title,
                    media_type=media_type,
                    season_number=season_number,
                    cards_waiting=sorted(cards_waiting_on),
                )
                time.sleep(delay_seconds)
                continue

            if uploaded_count > 0:
                break

            plex_seasons_missing = int(stats.get("plex_seasons_missing", 0))
            if matched_count > 0 and plex_seasons_missing > 0 and attempt < attempts:
                log_info(
                    LogTags.UPLOADER,
                    f"Found {title}{year_label} but the server has not scanned Season {int(season_number or 0):02d} yet; "
                    f"checking again in {delay_seconds}s (attempt {attempt} of {attempts})",
                    attempt=attempt,
                    max_attempts=attempts,
                    title=title,
                    media_type=media_type,
                    season_number=season_number,
                    matched=matched_count,
                    plex_seasons_missing=plex_seasons_missing,
                )
                time.sleep(delay_seconds)
                continue

            if matched_count > 0:
                log_info(
                    LogTags.UPLOADER,
                    f"{title}{year_label} is already up to date; nothing to upload",
                    attempt=attempt,
                    max_attempts=attempts,
                    title=title,
                    media_type=media_type,
                    season_number=season_number,
                    matched=matched_count,
                    uploaded=uploaded_count,
                )
                break

            if attempt < attempts:
                no_match_reasons = format_unmatched_reasons(stats.get("unmatched_reasons"))
                loading_servers = _webhook_loading_servers(service)
                log_info(
                    LogTags.UPLOADER,
                    (
                        f"Waiting for {', '.join(loading_servers)} to finish loading {title}{year_label}; "
                        f"{_looking_text(delay_seconds)} (attempt {attempt} of {attempts})"
                    ) if loading_servers else (
                        f"Waiting for {_webhook_wait_text(service, pending_servers, f'{title}{year_label}')}; "
                        f"{_looking_text(delay_seconds)} (attempt {attempt} of {attempts})"
                    ) if pending_servers and _unanswered_servers(service) else (
                        f"No media server has {title}{year_label} yet"
                        + (f" ({no_match_reasons})" if no_match_reasons else "")
                        + f"; {_looking_text(delay_seconds)} (attempt {attempt} of {attempts})"
                    ),
                    attempt=attempt,
                    max_attempts=attempts,
                    title=title,
                    media_type=media_type,
                )
                _wait_for_a_server(job_id, service, parsed_payload, media_type, delay_seconds)

        if not result.get("success", False):
            raise Exception(result.get("error", "Webhook upload failed"))

        # When a pending-server retry never resolved, the last attempt reports the earlier
        # upload as "already current"; report the attempt that actually uploaded.
        if last_uploading_result is not None and int(result.get("stats", {}).get("uploaded", 0)) == 0:
            result = last_uploading_result
        pending_servers = _webhook_pending_servers(service)
        loading_servers = [server for server in _webhook_loading_servers(service) if server in pending_servers]
        unanswered_servers = _unanswered_servers(service)

        stats = result.get("stats", {})
        uploaded_count = int(stats.get("uploaded", 0))
        matched_count = int(stats.get("matched", 0))
        scanned_count = int(stats.get("scanned", 0))
        match_detail = _format_match_detail(stats)
        # Artwork counted separately from posters, same as the full upload reports it.
        wh_artwork = stats.get("artwork") if isinstance(stats.get("artwork"), dict) else {}
        wh_artwork_scanned = int(wh_artwork.get("scanned", 0))
        wh_artwork_uploaded = int(wh_artwork.get("uploaded", 0))
        wh_artwork_by_type = wh_artwork.get("by_type") if isinstance(wh_artwork.get("by_type"), dict) else {}
        if wh_artwork_scanned:
            match_detail += f" | artwork {_format_match_detail(wh_artwork, waits_for='an episode')}"
        # What the job matched and sent, artwork included.
        any_matched = matched_count + int(wh_artwork.get("matched", 0))
        any_uploaded = uploaded_count + wh_artwork_uploaded

        if any_matched == 0 and any_uploaded == 0:
            if saw_retryable_preflight_failure and not saw_non_preflight_processing:
                log_error(
                    LogTags.UPLOADER,
                    "Webhook failed after retries: server connectivity preflight failed on all attempts; matching never ran",
                    attempts=attempts,
                    media_type=media_type,
                    title=title,
                    season_number=season_number,
                    preflight_connectivity_failed=True,
                    matching_skipped=True,
                )
            elif unanswered_servers:
                log_error(
                    LogTags.UPLOADER,
                    f"Webhook failed after retries: {', '.join(unanswered_servers)} did not answer, "
                    f"and no other server had {title}{year_label}",
                    attempts=attempts,
                    media_type=media_type,
                    title=title,
                    season_number=season_number,
                    unanswered_servers=unanswered_servers,
                )
            else:
                no_match_reasons = format_unmatched_reasons(stats.get("unmatched_reasons"))
                log_warning(
                    LogTags.UPLOADER,
                    "Webhook failed after retries: servers reachable but no matches were found"
                    + (f" ({no_match_reasons})" if no_match_reasons else ""),
                    attempts=attempts,
                    media_type=media_type,
                    title=title,
                    season_number=season_number,
                    preflight_connectivity_failed=False,
                    matching_skipped=False,
                    matched=matched_count,
                    uploaded=uploaded_count,
                )
            raise Exception(
                f"No server match found after {attempts} attempt(s) for {media_type}: {title}"
                + _did_not_answer_note(unanswered_servers)
            )

        # The uploads waited for the servers already; an imported episode may still be on its way in.
        badged = badge_the_rest(attempts - attempt + 1, wait_for_servers=False)

        update_job_state(
            db,
            job,
            status=JOB_STATUS_COMPLETED,
            progress=100,
            message=_webhook_completion_message(
                title, match_detail, any_uploaded, missing_targets,
                pending_servers=pending_servers, loading_servers=loading_servers,
                unanswered_servers=unanswered_servers, badged=badged,
            ),
            completed_at=datetime.now(timezone.utc),
        )

        if unanswered_servers:
            log_error(
                LogTags.UPLOADER,
                f"{', '.join(unanswered_servers)} did not answer, so nothing was sent there for {title}{year_label}; "
                "the next full upload run sends it once that server is back",
                media_type=media_type,
                title=title,
                season_number=season_number,
                attempts=attempts,
                unanswered_servers=unanswered_servers,
            )
        not_scanned = [server for server in pending_servers if server not in loading_servers and server not in unanswered_servers]
        if not_scanned:
            log_warning(
                LogTags.UPLOADER,
                f"{', '.join(not_scanned)} never showed {title}{year_label} across {attempts} attempt(s); "
                "the next full upload run pushes it once that server has scanned it. If that server should not get "
                "this Arr instance's items, map the instance's libraries on the Asset Upload page",
                media_type=media_type,
                title=title,
                season_number=season_number,
                attempts=attempts,
                pending_servers=not_scanned,
            )
        if loading_servers:
            log_warning(
                LogTags.UPLOADER,
                f"{', '.join(loading_servers)} was still loading the details of {title}{year_label} after {attempts} attempt(s); "
                "the next full upload run sends its poster. A metadata refresh of the item in Plex gets it loading again",
                media_type=media_type,
                title=title,
                season_number=season_number,
                attempts=attempts,
                loading_servers=loading_servers,
            )

        if any_matched > 0 and any_uploaded == 0:
            log_warning(
                LogTags.UPLOADER,
                (
                    f"Webhook found the item but has no local poster for {', '.join(missing_targets)}; nothing uploaded"
                    if missing_targets
                    else "Webhook matched an item but performed no upload"
                ),
                media_type=media_type,
                title=title,
                season_number=season_number,
                matched=matched_count,
                scanned=scanned_count,
            )

        _finish_overlays(service)  # the overlay summary reads inside the section, before its end line
        log_success(
            LogTags.UPLOADER,
            f"Webhook finished for {title}{year_label}{season_label}",
            media_type=media_type,
            title=title,
            season_number=season_number,
            remove_overlay_label=remove_overlay_label,
            scanned=scanned_count,
            matched=matched_count,
            uploaded=uploaded_count,
            plex_targets=int(stats.get("plex_targets", 0)),
            multi_library_assets=int(stats.get("multi_library_assets", 0)),
            artwork_scanned=wh_artwork_scanned,
            artwork_uploaded=wh_artwork_uploaded,
            skipped=int(stats.get("skipped", 0)),
            errors=int(stats.get("errors", 0)),
        )

        media_label = str(media_type or "item").strip().lower()
        pretty_media = "Movie" if media_label == "movie" else "Show" if media_label == "show" else "Season" if media_label == "season" else media_label.title()

        year_discrepancy_text = _format_year_discrepancy_text(year_discrepancies)
        if year_discrepancy_text:
            log_debug(
                LogTags.UPLOADER,
                f"Webhook year discrepancy: {year_discrepancy_text}",
                media_type=media_type,
                title=title,
                season_number=season_number,
                discrepancies=year_discrepancies,
            )

        # A poster or an episode card going up is news; other artwork rides along with its poster's.
        cards_uploaded = int(wh_artwork_by_type.get("card", 0))
        if uploaded_count > 0 or cards_uploaded > 0:
            cards_text = f"{cards_uploaded:,} episode card{'' if cards_uploaded == 1 else 's'}"
            discord_fields = [
                {"name": "Media", "value": pretty_media, "inline": True},
                {"name": "Title", "value": str(title), "inline": True},
                {"name": "Uploaded", "value": str(int(stats.get("uploaded_files", 0))) if uploaded_count > 0 else cards_text, "inline": True},
            ]
            if wh_artwork_scanned:
                # Same builder the full run uses, so a webhook embed reads like a full one.
                discord_fields += _discord_outcome_fields(
                    "Artwork",
                    wh_artwork,
                    dry_run=False,
                    type_counts=[
                        ("Logos", int(wh_artwork_by_type.get("logo", 0))),
                        ("Backgrounds", int(wh_artwork_by_type.get("background", 0))),
                        ("Squareart", int(wh_artwork_by_type.get("squareart", 0))),
                        ("Episode cards", int(wh_artwork_by_type.get("card", 0))),
                    ],
                )
            discord_fields += _instance_fields(stats.get("by_instance"), dry_run=False)
            discord_fields += _did_not_answer_fields(unanswered_servers)
            if year_discrepancy_text:
                discord_fields.append(
                    {"name": "⚠️ Year Discrepancy", "value": year_discrepancy_text, "inline": False}
                )
            send_notification(
                db,
                feature_key="asset_upload",
                event_type="success",
                title="Asset Upload",
                description=f"Uploaded {pretty_media if uploaded_count > 0 else 'episode cards'}: {title}{season_text}",
                fields=discord_fields,
                color=0xFFB74D if year_discrepancy_text or unanswered_servers else 0x4CAF50,
            )

        log_section_end(LogTags.UPLOADER, "Webhook Upload Complete")


def run_plex_single_manual_background_job(
    job_id: int,
    payload: Dict[str, Any],
) -> None:
    with _upload_job(job_id, _SINGLE_UPLOAD) as run:
        db = run.db
        job = run.find_job()
        if not job:
            return

        title = str(payload.get("title") or "").strip()
        media_type = str(payload.get("media_type") or "").strip().lower()
        season_number = payload.get("season_number")
        dry_run = bool(payload.get("dry_run", False))
        reapply = bool(payload.get("reapply", False))
        remove_overlay_label = bool(payload.get("remove_overlay_label", False))
        rename_before_upload = bool(payload.get("rename_before_upload", True))

        run.start(format_start_message("manual single upload", qualifier=f"for {media_type}: {title}"), progress=8)

        preupload_payload = {
            "media_type": media_type,
            "title": title,
            "year": payload.get("year"),
            "season_number": season_number,
            "tmdb_id": payload.get("tmdb_id"),
            "tvdb_id": payload.get("tvdb_id"),
            "imdb_id": payload.get("imdb_id"),
        }
        preupload_summary: Dict[str, Any] = {}
        if rename_before_upload:
            preupload_summary = _run_webhook_preupload_rename_pass(
                db, job, preupload_payload, dry_run=dry_run, artwork=_get_upload_artwork_enabled(db),
            )
            if not isinstance(preupload_summary, dict):
                preupload_summary = {}
        else:
            log_info(LogTags.UPLOADER, "Skipping rename pass before upload (rename_before_upload=False)")

        service = run.service = AssetUploadService(db, upload_delay_ms=_get_manual_upload_delay_ms(db))

        # Build a targeted Plex index scoped to just this item
        targeted_context_error = service.prepare_webhook_context(
            tmdb_id=payload.get("tmdb_id"),
            tvdb_id=payload.get("tvdb_id"),
            imdb_id=payload.get("imdb_id"),
            title=title,
            year=payload.get("year"),
            media_type=media_type,
            allow_full_fallback=True,
            ask_again=True,  # no retry loop in this job: a server that does not answer is asked again inside the search
        )
        if targeted_context_error:
            log_warning(
                LogTags.UPLOADER,
                f"Manual single upload: targeted index build failed — '{targeted_context_error}'; "
                "run_single_upload will rebuild context",
                title=title,
                media_type=media_type,
                error=targeted_context_error,
            )

        progress_callback = _upload_progress(
            db, job, job_id, "Manual single upload",
            start=max(35, int(job.progress or 0)), end=95, about=f"{media_type}: {title}", dry_run=dry_run,
        )

        result = service.run_single_upload(
            media_type=media_type,
            title=title,
            year=payload.get("year"),
            season_number=season_number,
            tmdb_id=payload.get("tmdb_id"),
            tvdb_id=payload.get("tvdb_id"),
            imdb_id=payload.get("imdb_id"),
            dry_run=dry_run,
            reapply=reapply,
            remove_overlay_label=remove_overlay_label,
            progress_callback=progress_callback,
            include_artwork=_get_upload_artwork_enabled(db),
            include_cards=_get_upload_cards_enabled(db),
        )

        if not result.get("success", False):
            raise Exception(result.get("error", "Single upload failed"))

        # What the title has no Posterflow file for, as a webhook does; the upload's own search still stands
        badged = _server_badge_note(
            _badge_server_images(
                db, job, job_id, service, preupload_payload, media_type, title, 1, 0,
                wait_for_servers=False, search_again=False, dry_run=dry_run,
            ),
            dry_run,
        )

        stats = result.get("stats", {})
        uploaded_label = "would_upload" if dry_run else "uploaded"
        uploaded_count = int(stats.get(uploaded_label, 0))
        matched_count = int(stats.get("matched", 0))
        scanned_count = int(stats.get("scanned", 0))
        match_detail = _format_match_detail(stats, dry_run=dry_run)
        artwork_stats = stats.get("artwork", {}) if isinstance(stats.get("artwork"), dict) else {}
        if int(artwork_stats.get("scanned", 0)):
            match_detail += f" | artwork {_format_match_detail(artwork_stats, dry_run=dry_run, waits_for='an episode')}"
        preupload_rename = preupload_summary.get("rename", {}) if isinstance(preupload_summary.get("rename", {}), dict) else {}
        preupload_border = preupload_summary.get("border", {}) if isinstance(preupload_summary.get("border", {}), dict) else {}

        preupload_details = ""
        if dry_run:
            rename_matched = int(preupload_rename.get("matched", 0))
            if bool(preupload_border.get("enabled", False)):
                border_changed = int(preupload_border.get("changed", 0))
                preupload_details = f", prep: rename matched {rename_matched:,}, border would_change {border_changed:,}"
            else:
                preupload_details = f", prep: rename matched {rename_matched:,}, border disabled"

        update_job_state(
            db,
            job,
            status=JOB_STATUS_COMPLETED,
            progress=100,
            message=format_complete_message(
                "Manual single upload",
                f"{title} — {match_detail}{preupload_details}{_did_not_answer_note(stats.get('servers_skipped'))}"
                + (f"; {badged}" if badged else ""),
            ),
            completed_at=datetime.now(timezone.utc),
        )

        log_success(
            LogTags.UPLOADER,
            "Manual single upload completed",
            media_type=media_type,
            title=title,
            season_number=season_number,
            dry_run=dry_run,
            remove_overlay_label=remove_overlay_label,
            scanned=scanned_count,
            matched=matched_count,
            uploaded=uploaded_count,
            plex_targets=int(stats.get("plex_targets", 0)),
            multi_library_assets=int(stats.get("multi_library_assets", 0)),
            **{f"unmatched_{reason}": int(count) for reason, count in (stats.get("unmatched_reasons") or {}).items() if int(count or 0)},
            skipped=int(stats.get("skipped", 0)),
            errors=int(stats.get("errors", 0)),
            preupload_rename_matched=int(preupload_rename.get("matched", 0)),
            preupload_border_changed=int(preupload_border.get("changed", 0)),
            preupload_border_enabled=bool(preupload_border.get("enabled", False)),
        )
        _finish_overlays(service)  # the overlay summary reads inside the section, before its end line
        log_section_end(LogTags.UPLOADER, "Single Upload Complete")

__all__ = [
    "run_asset_upload_background_job",
    "run_plex_webhook_background_job",
    "run_plex_single_manual_background_job",
]
