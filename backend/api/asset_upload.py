import json
from pathlib import Path
import re
import traceback
from typing import Any, Callable, Dict, Optional
from urllib.parse import quote, urlencode

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import FileResponse, Response
from starlette.concurrency import run_in_threadpool
from pydantic import BaseModel
from sqlalchemy import or_
from sqlalchemy.orm import Session

from api.asset_upload_models import (
    AssetUploadStarted, ManualUploadSettings, ManualUploadSettingsSaved, ServerSearchResults, UploadCacheCleared, UploadCachePage,
    UploadCacheSummary, UploadLibraryOverride, UploadLibraryOverrideSaved, WebhookDedupeCleared, WebhookDedupeEntries, WebhookStats,
    WebhookStatsReset, WebhookToken, WebhookTokenReplaced, WebhookUploadSettings, WebhookUploadSettingsSaved,
)
from api.settings import SaveLibraryConfigRequest
from core.auth import (
    get_or_create_webhook_token,
    is_password_set,
    regenerate_webhook_token,
    verify_webhook_token,
)
from core.job_queue import job_queue
from core.logging import (
    LogTags,
    log_error,
    log_info,
    log_warning,
)
from database import get_db
from models.job import (
    JOB_STATUS_PENDING,
    JOB_TYPE_ASSET_UPLOAD,
    JOB_TYPE_ASSET_UPLOAD_SINGLE,
    JOB_TYPE_ASSET_UPLOAD_WEBHOOK,
    JOB_TYPE_WORKFLOW,
    create_job,
    format_start_message,
)
from modules.flow import run_flow_background_job
from models.drive import Drive
from models.poster import Poster
from models.setting import get_setting, upsert_setting
from util.library_configs import media_libraries_only
from util.media_server.instances import is_jellyfin_instance, is_tofa_instance, thumb_proxy_url
from modules.upload import (
    PLEX_WEBHOOK_RETRY_ATTEMPTS,
    PLEX_WEBHOOK_RETRY_ATTEMPTS_MAX,
    PLEX_WEBHOOK_RETRY_DELAY_SECONDS,
    PLEX_WEBHOOK_RETRY_DELAY_SECONDS_MAX,
    POSTER_ID_PATTERN,
    SETTING_PLEX_LIBRARY_CONFIG,
    SETTING_ASSET_UPLOAD_LIBRARY_OVERRIDE,
    SETTING_ASSET_UPLOAD_MANUAL_DRY_RUN,
    SETTING_ASSET_UPLOAD_MANUAL_REAPPLY,
    SETTING_ASSET_UPLOAD_MANUAL_REMOVE_OVERLAY_LABEL,
    SETTING_ASSET_UPLOAD_MANUAL_RENAME_BEFORE_UPLOAD,
    SETTING_ASSET_UPLOAD_MANUAL_SYNC_BEFORE_UPLOAD,
    SETTING_ASSET_UPLOAD_MANUAL_BORDER_BEFORE_UPLOAD,
    SETTING_ASSET_UPLOAD_MANUAL_UPLOAD_DELAY_MS,
    SETTING_PLEX_WEBHOOK_UPLOAD_DELAY_MS,
    SETTING_PLEX_WEBHOOK_ENABLED,
    SETTING_PLEX_WEBHOOK_REMOVE_OVERLAY_LABEL,
    SETTING_PLEX_WEBHOOK_ARTWORK,
    SETTING_PLEX_WEBHOOK_CARDS,
    SETTING_PLEX_WEBHOOK_RENAME_THEN_UPLOAD,
    SETTING_PLEX_WEBHOOK_ADOPT_EXISTING_PROCESSED,
    SETTING_PLEX_WEBHOOK_RETRY_ATTEMPTS,
    SETTING_PLEX_WEBHOOK_RETRY_DELAY_SECONDS,
    _attach_server_labels as attach_server_labels,
    _build_cache_clear_response as build_cache_clear_response,
    _build_cache_export_payload as build_cache_export_payload,
    _cache_summary as cache_summary,
    _fast_cache_summary as fast_cache_summary,
    _clear_webhook_dedupe_cache as clear_webhook_dedupe_cache,
    _coerce_webhook_retry_int as coerce_webhook_retry_int,
    _increment_webhook_stat as increment_webhook_stat,
    _is_duplicate_webhook_event as is_duplicate_webhook_event,
    LATE_HANDED,
    _claim_webhook_season as claim_webhook_season,
    _close_webhook_season as close_webhook_season,
    _episode_names as episode_names,
    _late_webhook_episodes as late_webhook_episodes,
    _webhook_season_job as webhook_season_job,
    _is_webhook_enabled as is_webhook_enabled,
    _is_webhook_remove_overlay_label_enabled as is_webhook_remove_overlay_label_enabled,
    _is_webhook_artwork_enabled as is_webhook_artwork_enabled,
    _is_webhook_cards_enabled as is_webhook_cards_enabled,
    _is_webhook_rename_then_upload_enabled as is_webhook_rename_then_upload_enabled,
    _is_webhook_adopt_existing_processed_enabled as is_webhook_adopt_existing_processed_enabled,
    _load_library_configs_setting as load_library_configs_setting,
    _load_asset_upload_file_cache as load_asset_upload_file_cache,
    _load_asset_upload_library_override as load_asset_upload_library_override,
    _load_priority_source_dir_context as load_priority_source_dir_context,
    _load_priority_source_dirs as load_priority_source_dirs,
    _load_webhook_stats as load_webhook_stats,
    _parse_arr_webhook_payload as parse_arr_webhook_payload,
    _parse_jellyfin_webhook_payload as parse_jellyfin_webhook_payload,
    _parse_plex_webhook_payload as parse_plex_webhook_payload,
    _parse_tofa_webhook_payload as parse_tofa_webhook_payload,
    _record_unknown_instance_token as record_unknown_instance_token,
    _reset_webhook_stats as reset_webhook_stats,
    _search_webhook_dedupe_entries as search_webhook_dedupe_entries,
    _get_manual_dry_run_enabled as get_manual_dry_run_enabled,
    _get_manual_reapply_enabled as get_manual_reapply_enabled,
    _get_manual_remove_overlay_label_enabled as get_manual_remove_overlay_label_enabled,
    _get_upload_artwork_enabled as get_upload_artwork_enabled,
    _get_upload_cards_enabled as get_upload_cards_enabled,
    SETTING_ASSET_UPLOAD_ARTWORK,
    SETTING_ASSET_UPLOAD_CARDS,
    _get_manual_rename_before_upload_enabled as get_manual_rename_before_upload_enabled,
    _get_manual_sync_before_upload_enabled as get_manual_sync_before_upload_enabled,
    _get_manual_border_before_upload_enabled as get_manual_border_before_upload_enabled,
    _get_manual_upload_delay_ms as get_manual_upload_delay_ms,
    _get_webhook_upload_delay_ms as get_webhook_upload_delay_ms,
    _get_webhook_retry_attempts as get_webhook_retry_attempts,
    _get_webhook_retry_delay_seconds as get_webhook_retry_delay_seconds,
    _extract_season_number_from_file_name as extract_season_number_from_file_name,
    run_asset_upload_background_job as run_asset_upload_background_job_module,
    run_plex_webhook_background_job as run_plex_webhook_background_job_module,
    run_plex_single_manual_background_job as run_plex_single_manual_background_job_module,
)
from util.media_types import LIBRARY_TYPES, TITLE_TYPES

router = APIRouter(prefix="/api/posterflow", tags=["asset-upload"])


def job_started_response(job_id: int, message: str) -> AssetUploadStarted:
    return AssetUploadStarted(success=True, job_id=job_id, message=message, status=JOB_STATUS_PENDING)


def log_job_queued(tag: str, label: str, job_id: int, suffix: str = "") -> None:
    log_info(tag, f"{label} queued in background (Job ID: {job_id}{suffix})")


def bool_to_setting(value: bool) -> str:
    return "true" if value else "false"


def build_manual_settings_response(db: Session) -> ManualUploadSettings:
    return ManualUploadSettings(
        dry_run=get_manual_dry_run_enabled(db),
        reapply=get_manual_reapply_enabled(db),
        remove_overlay_label=get_manual_remove_overlay_label_enabled(db),
        sync_before_upload=get_manual_sync_before_upload_enabled(db),
        rename_before_upload=get_manual_rename_before_upload_enabled(db),
        border_before_upload=get_manual_border_before_upload_enabled(db),
        upload_delay_ms=get_manual_upload_delay_ms(db),
        upload_artwork=get_upload_artwork_enabled(db),
        upload_cards=get_upload_cards_enabled(db),
    )


def build_webhook_settings_response(db: Session) -> WebhookUploadSettings:
    return WebhookUploadSettings(
        enabled=is_webhook_enabled(db),
        remove_overlay_label=is_webhook_remove_overlay_label_enabled(db),
        artwork=is_webhook_artwork_enabled(db),
        cards=is_webhook_cards_enabled(db),
        rename_then_upload=is_webhook_rename_then_upload_enabled(db),
        adopt_existing_processed=is_webhook_adopt_existing_processed_enabled(db),
        retry_attempts=get_webhook_retry_attempts(db),
        retry_delay_seconds=get_webhook_retry_delay_seconds(db),
        upload_delay_ms=get_webhook_upload_delay_ms(db),
    )


def build_library_override_response(db: Session, override: Dict[str, Any]) -> UploadLibraryOverride:
    global_configs = media_libraries_only(load_library_configs_setting(db, SETTING_PLEX_LIBRARY_CONFIG))
    return UploadLibraryOverride(
        enabled=bool(override.get("enabled", False)),
        configs=media_libraries_only(override.get("configs", [])),
        global_configs=global_configs,
    )


def raise_internal_error(context: str, error: Exception) -> None:
    log_error(LogTags.UPLOADER, f"{context}: {error}\n{traceback.format_exc()}")
    raise HTTPException(status_code=500, detail=context)


def get_required_source_dirs(db: Session, empty_message: str) -> list[str]:
    source_dirs, source_dirs_error = load_priority_source_dirs(db)
    if source_dirs_error:
        raise HTTPException(status_code=400, detail=source_dirs_error)
    if not source_dirs:
        raise HTTPException(status_code=400, detail=empty_message)
    return source_dirs


def normalize_single_manual_payload(
    payload: "AssetUploadSingleManualRequest",
) -> tuple[str, str, Dict[str, Any], str]:
    media_type = payload.media_type.strip().lower()
    if media_type not in TITLE_TYPES:
        raise HTTPException(status_code=400, detail="media_type must be 'movie', 'show', or 'collection'.")

    title = payload.title.strip()
    if not title:
        raise HTTPException(status_code=400, detail="title is required.")

    run_payload = payload.model_dump()
    run_payload["media_type"] = media_type
    run_payload["title"] = title
    normalized_imdb = run_payload.get("imdb_id")
    if isinstance(normalized_imdb, str):
        run_payload["imdb_id"] = normalized_imdb.strip().lower() or None

    item_label = f"{media_type}: {title}"
    if isinstance(payload.season_number, int):
        item_label += f" (Season {payload.season_number})"

    return media_type, title, run_payload, item_label


def resolve_authorized_source_image_path(source_path_raw: str, source_dirs: list[str]) -> Path:
    try:
        requested_path = Path(source_path_raw).resolve()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid source image path.")

    if not requested_path.exists() or not requested_path.is_file():
        raise HTTPException(status_code=404, detail="Source image not found.")

    for source_dir in source_dirs:
        source_root: Path | None = None
        try:
            source_root = Path(source_dir).resolve()
            requested_path.relative_to(source_root)
            return requested_path
        except Exception:
            source_root = None

    raise HTTPException(status_code=403, detail="Source image is outside allowed source folders.")


def _extract_source_metadata(source_file: Path) -> Dict[str, Any]:
    generic_file_stems = {
        "poster",
        "folder",
        "background",
        "fanart",
        "cover",
        "season",
    }

    file_stem_raw = source_file.stem.strip()
    file_stem_clean = re.sub(r"\{[^}]+\}", "", file_stem_raw).strip()
    file_stem_normalized = file_stem_clean.lower().replace("_", " ").replace(".", " ").strip()
    file_stem_is_generic = any(
        file_stem_normalized == generic
        or file_stem_normalized.startswith(f"{generic} ")
        for generic in generic_file_stems
    )

    parent_name = source_file.parent.name
    parent_clean = re.sub(r"\{[^}]+\}", "", parent_name).strip()

    grandparent_name = source_file.parent.parent.name if source_file.parent.parent else ""
    grandparent_clean = re.sub(r"\{[^}]+\}", "", grandparent_name).strip()

    candidate_title = file_stem_clean if file_stem_clean and not file_stem_is_generic else parent_clean
    if not candidate_title or candidate_title.lower() in {"assets", "posters", "custom"}:
        candidate_title = grandparent_clean or parent_clean or file_stem_clean or parent_name

    year_match = re.search(r"\((\d{4})\)", candidate_title)
    year_value = int(year_match.group(1)) if year_match else None
    title_value = re.sub(r"\(\d{4}\)", "", candidate_title).strip() or candidate_title
    title_value = re.sub(r"[_\.]+", " ", title_value).strip()

    ids: Dict[str, Optional[str]] = {"tmdb": None, "tvdb": None, "imdb": None}
    for source, value in POSTER_ID_PATTERN.findall(str(source_file)):
        key = source.strip().lower()
        parsed_value = value.strip()
        ids[key] = parsed_value.lower() if key == "imdb" else parsed_value

    season_number = extract_season_number_from_file_name(source_file.name)

    if season_number is not None or ids.get("tvdb"):
        media_type = "show"
    elif not year_value:
        media_type = "collection"
    else:
        media_type = "movie"

    return {
        "title": title_value,
        "year": year_value,
        "season_number": season_number,
        "media_type": media_type,
        "tmdb_id": int(ids["tmdb"]) if isinstance(ids.get("tmdb"), str) and str(ids["tmdb"]).isdigit() else None,
        "tvdb_id": int(ids["tvdb"]) if isinstance(ids.get("tvdb"), str) and str(ids["tvdb"]).isdigit() else None,
        "imdb_id": ids["imdb"],
    }


class AssetUploadRunRequest(BaseModel):
    """Payload for manual asset upload runs."""
    dry_run: bool = False
    reapply: bool = False
    remove_overlay_label: bool = False
    sync_before_upload: bool = False
    rename_before_upload: bool = False
    border_before_upload: bool = False


class PlexWebhookSettingsRequest(BaseModel):
    """Payload for Plex webhook settings."""
    enabled: bool
    remove_overlay_label: bool = True
    artwork: bool = False
    cards: bool = False
    rename_then_upload: bool = True
    adopt_existing_processed: bool = True
    retry_attempts: int = PLEX_WEBHOOK_RETRY_ATTEMPTS
    retry_delay_seconds: int = PLEX_WEBHOOK_RETRY_DELAY_SECONDS
    upload_delay_ms: int = 50


class PlexManualSettingsRequest(BaseModel):
    """Payload for persisted manual run options on the Asset Upload page."""
    dry_run: bool = True
    reapply: bool = False
    remove_overlay_label: bool = False
    sync_before_upload: bool = False
    rename_before_upload: bool = True
    border_before_upload: bool = False
    upload_delay_ms: int = 50
    # Also governs the workflow's Asset Upload step; the webhook has its own toggle.
    upload_artwork: bool = False
    upload_cards: bool = False


class PlexLibraryOverrideSettingsRequest(BaseModel):
    """Payload for Asset Upload page-specific library override settings."""
    enabled: bool
    configs: list[SaveLibraryConfigRequest] = []


class AssetUploadCacheClearRequest(BaseModel):
    """Payload for clearing asset upload file cache."""
    file_path: Optional[str] = None


class PlexWebhookDedupeClearRequest(BaseModel):
    """Payload for clearing webhook duplicate suppression cache."""
    clear_all: bool = False
    instance: Optional[str] = None
    source: Optional[str] = None
    event_type: Optional[str] = None
    media_type: Optional[str] = None
    title: Optional[str] = None
    year: Optional[int] = None
    season_number: Optional[int] = None


class AssetUploadSingleManualRequest(BaseModel):
    """Payload for manually uploading a single source poster target to Plex."""
    media_type: str
    title: str
    year: Optional[int] = None
    season_number: Optional[int] = None
    tmdb_id: Optional[int] = None
    tvdb_id: Optional[int] = None
    imdb_id: Optional[str] = None
    plex_rating_key: Optional[str] = None
    dry_run: bool = False
    reapply: bool = False
    remove_overlay_label: bool = False
    rename_before_upload: bool = True


@router.post("/asset-upload/run")
def run_asset_upload(
    payload: Optional[AssetUploadRunRequest] = None,
    db: Session = Depends(get_db)
) -> AssetUploadStarted:
    """
    Start manual asset upload job in background.
    Returns immediately with job_id while upload executes asynchronously.
    """
    try:
        dry_run = payload.dry_run if payload else False
        reapply = payload.reapply if payload else False
        remove_overlay_label = payload.remove_overlay_label if payload else False
        rename_before_upload = payload.rename_before_upload if payload else False
        sync_before_upload = payload.sync_before_upload if payload else False
        border_before_upload = payload.border_before_upload if payload else False

        # Build a workflow config override from the pre-upload toggles.
        run_workflow_first = sync_before_upload or rename_before_upload or border_before_upload
        if run_workflow_first:
            workflow_config = {
                "sync_drives":       {"enabled": sync_before_upload,    "stop_on_error": True},
                "rename_assets":     {"enabled": rename_before_upload,  "stop_on_error": True},
                "border_replacer":   {"enabled": border_before_upload,  "stop_on_error": False},
                "detect_unmatched": {"enabled": False, "stop_on_error": False},
            }
            workflow_job = create_job(
                db,
                job_type=JOB_TYPE_WORKFLOW,
                message="Pre-upload workflow queued…",
            )
            log_job_queued(LogTags.UPLOADER, "Pre-upload workflow", workflow_job.id)
            job_queue.submit(
                run_flow_background_job,
                workflow_job.id,
                workflow_job.id,
                dry_run,
                "asset_upload",   # triggered_by
                workflow_config, # config_override
                db=db,
            )

        job = create_job(
            db,
            job_type=JOB_TYPE_ASSET_UPLOAD,
            message=format_start_message(
                "asset upload",
                dry_run=dry_run,
                qualifier="(reapply)" if reapply else None,
            ),
        )
        job_id = job.id

        log_job_queued(LogTags.UPLOADER, "Asset upload", job_id)

        job_queue.submit(
            run_asset_upload_background_job_module,
            job_id,
            job_id,
            dry_run,
            reapply,
            remove_overlay_label,
            db=db,
        )

        return job_started_response(
            job_id,
            "Asset upload queued in background. Monitor progress via job status.",
        )

    except HTTPException:
        raise
    except Exception as e:
        raise_internal_error("Failed to start asset upload", e)


@router.get("/asset-upload/source-search")
def search_asset_upload_source_assets(
    q: str,
    limit: int = 100,
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Search prioritized source poster records from database for single-poster asset upload candidates."""
    try:
        query = q.strip()
        if not query:
            return {
                "query": "",
                "count": 0,
                "items": [],
            }

        safe_limit = max(1, min(limit, 300))
        raw_limit = min(safe_limit * 8, 4000)
        source_dir_context, source_dirs_error = load_priority_source_dir_context(db)
        if source_dirs_error:
            raise HTTPException(status_code=400, detail=source_dirs_error)

        allowed_drive_ids = [int(entry["drive_id"]) for entry in source_dir_context if isinstance(entry.get("drive_id"), int)]
        if not allowed_drive_ids:
            return {
                "query": query,
                "count": 0,
                "items": [],
            }

        source_roots: list[tuple[Path, str, str]] = []
        for entry in source_dir_context:
            raw_path = entry.get("path")
            if not isinstance(raw_path, str) or not raw_path.strip():
                continue
            source_root: Path | None = None
            try:
                source_root = Path(raw_path).resolve()
            except Exception:
                source_root = None
            if source_root is None:
                continue
            source_roots.append(
                (
                    source_root,
                    str(entry.get("drive_name") or "Unknown"),
                    str(entry.get("drive_type") or "custom"),
                )
            )

        rows = (
            db.query(Poster, Drive)
            .join(Drive, Poster.drive_id == Drive.drive_id)
            .filter(
                Drive.id.in_(allowed_drive_ids),
                or_(
                    Poster.file_name.ilike(f"%{query}%"),
                    Poster.file_path.ilike(f"%{query}%"),
                ),
            )
            .order_by(Poster.file_path.asc())
            .limit(raw_limit)
            .all()
        )

        items: list[Dict[str, Any]] = []
        for poster, _drive in rows:
            source_file: Path | None = None
            try:
                source_file = Path(poster.file_path).resolve()
            except Exception:
                source_file = None
            if source_file is None:
                continue

            drive_name = "Unknown"
            drive_type = "custom"
            in_allowed_root = False
            for source_root, source_drive_name, source_drive_type in source_roots:
                is_within_source_root = False
                try:
                    source_file.relative_to(source_root)
                    is_within_source_root = True
                except Exception:
                    is_within_source_root = False
                if is_within_source_root:
                    in_allowed_root = True
                    drive_name = source_drive_name
                    drive_type = source_drive_type
                    break

            if not in_allowed_root:
                continue

            metadata = _extract_source_metadata(source_file)
            title_lower = str(metadata.get("title") or "").lower()
            file_name_lower = source_file.name.lower()
            if query.lower() not in title_lower and query.lower() not in file_name_lower:
                continue

            items.append(
                {
                    "media_type": metadata["media_type"],
                    "title": metadata["title"],
                    "year": metadata["year"],
                    "season_number": metadata["season_number"],
                    "tmdb_id": metadata["tmdb_id"],
                    "tvdb_id": metadata["tvdb_id"],
                    "imdb_id": metadata["imdb_id"],
                    "source_file": str(source_file),
                    "source_file_name": source_file.name,
                    "preview_url": f"/api/posterflow/asset-upload/source-image?path={quote(str(source_file), safe='')}",
                    "drive_name": drive_name,
                    "drive_type": drive_type,
                }
            )

        deduped: list[Dict[str, Any]] = []
        seen: set[tuple[Any, ...]] = set()
        for item in items:
            key = (
                item.get("media_type"),
                item.get("title"),
                item.get("year"),
                item.get("season_number"),
                item.get("tmdb_id"),
                item.get("tvdb_id"),
                item.get("imdb_id"),
                item.get("source_file"),
            )
            if key in seen:
                continue
            seen.add(key)
            deduped.append(item)
            if len(deduped) >= safe_limit:
                break

        return {
            "query": query,
            "count": len(deduped),
            "items": deduped,
        }
    except HTTPException:
        raise
    except Exception as e:
        raise_internal_error("Failed searching plex source assets", e)


@router.get("/asset-upload/source-image")
def get_asset_upload_source_image(
    path: str,
    db: Session = Depends(get_db),
) -> FileResponse:
    """Stream a source poster image when it exists inside configured priority source folders."""
    source_path_raw = path.strip()
    if not source_path_raw:
        raise HTTPException(status_code=400, detail="path is required")

    source_dirs = get_required_source_dirs(db, "No source folders available for preview.")
    requested_path = resolve_authorized_source_image_path(source_path_raw, source_dirs)

    return FileResponse(str(requested_path))


def even_shares(found: list[int], limit: int) -> list[int]:
    """How many of the limit each server gets: an even share, and what one leaves unused goes to those with more."""
    shares = [0] * len(found)
    left = limit
    while left > 0:
        wanting = [index for index, count in enumerate(found) if count > shares[index]]
        if not wanting:
            break
        each = max(1, left // len(wanting))
        for index in wanting:
            take = min(each, found[index] - shares[index], left)
            shares[index] += take
            left -= take
    return shares


@router.get("/asset-upload/plex-search")
def search_plex_items(
    q: str,
    media_type: Optional[str] = None,
    limit: int = 25,
    db: Session = Depends(get_db),
) -> ServerSearchResults:
    """Search configured media servers directly for movies, shows, and collections matching the query."""
    try:
        from util.media_server.client import create_media_server_client

        query = q.strip()
        if not query:
            return {"query": "", "count": 0, "items": []}

        safe_limit = max(1, min(limit, 100))

        plex_instances_setting = get_setting(db, 'plex_instances')
        if not plex_instances_setting or not plex_instances_setting.value:
            return {"query": query, "count": 0, "items": [], "error": "No media server instances configured."}

        try:
            plex_instances = json.loads(plex_instances_setting.value)
        except Exception:
            return {"query": query, "count": 0, "items": [], "error": "Invalid media server instances configuration."}

        # Plex libtype codes: 1=movie, 2=show, 18=collection
        mt = (media_type or "").strip().lower()
        if mt == "movie":
            libtypes = ["movie"]
        elif mt == "show":
            libtypes = ["show"]
        elif mt == "collection":
            libtypes = ["collection"]
        else:
            libtypes = list(TITLE_TYPES)

        found: list[list[Dict[str, Any]]] = []
        seen_keys: set[str] = set()

        for instance in plex_instances:
            if not isinstance(instance, dict):
                continue
            url = str(instance.get("url", "")).strip()
            api_key = str(instance.get("api_key", "")).strip()
            instance_name = str(instance.get("name", "Plex")).strip()
            if not url or not api_key:
                continue

            client = create_media_server_client(instance)
            if client is None:
                log_error(LogTags.UPLOADER, f"Media server search: failed to connect to '{instance_name}'")
                continue

            try:
                results = client.search(query, media_types=libtypes, limit=safe_limit)
            except Exception as e:
                log_error(LogTags.UPLOADER, f"Media server search: error searching on '{instance_name}': {e}")
                continue

            items: list[Dict[str, Any]] = []
            for result in results:
                rating_key = result.item_id or None
                item_key = f"{instance_name}:{rating_key}"
                if item_key in seen_keys:
                    continue
                seen_keys.add(item_key)

                item_type = str(result.item_type or "").lower()

                # Provider ids for ID-based matching
                tmdb_id: Optional[int] = None
                tvdb_id: Optional[int] = None
                provider_ids = result.provider_ids or {}
                if str(provider_ids.get("tmdb") or "").isdigit():
                    tmdb_id = int(provider_ids["tmdb"])
                if str(provider_ids.get("tvdb") or "").isdigit():
                    tvdb_id = int(provider_ids["tvdb"])
                imdb_id: Optional[str] = provider_ids.get("imdb")

                thumb_url = thumb_proxy_url(instance_name, result.thumb_path)

                items.append({
                    "media_type": item_type,
                    "title": str(result.title or ""),
                    "year": result.year,
                    "tmdb_id": tmdb_id,
                    "tvdb_id": tvdb_id,
                    "imdb_id": imdb_id,
                    "plex_rating_key": rating_key,
                    "plex_instance": instance_name,
                    "library_name": str(result.library_name or ""),
                    "thumb_url": thumb_url,
                })

                if len(items) >= safe_limit:
                    break
            found.append(items)

        # The servers share the limit, so one with many matches leaves room for the others
        shares = even_shares([len(items) for items in found], safe_limit)
        items = [item for server_items, share in zip(found, shares) for item in server_items[:share]]
        return {"query": query, "count": len(items), "items": items}

    except HTTPException:
        raise
    except Exception as e:
        raise_internal_error("Failed to search media servers", e)


@router.get("/asset-upload/plex-thumb")
def get_plex_thumb(
    instance: str,
    key: str,
    db: Session = Depends(get_db),
) -> Response:
    """Proxy a media server thumbnail image through the backend to avoid CORS issues."""
    try:
        import requests as _requests

        plex_instances_setting = get_setting(db, 'plex_instances')
        if not plex_instances_setting or not plex_instances_setting.value:
            raise HTTPException(status_code=404, detail="No media server instances configured.")

        plex_cfg = next(
            (
                i for i in json.loads(plex_instances_setting.value)
                if isinstance(i, dict) and i.get("name") == instance
            ),
            None,
        )
        if not plex_cfg:
            raise HTTPException(status_code=404, detail="Media server instance not found.")

        url = str(plex_cfg["url"]).rstrip("/")
        token = str(plex_cfg["api_key"])

        # Validate key to prevent SSRF: must be a relative path starting with /
        # No scheme separators, credential separators, or control characters allowed
        if not key.startswith("/") or any(c in key for c in ("@", "://", "\n", "\r", "\x00")):
            raise HTTPException(status_code=400, detail="Invalid thumbnail key.")

        # Downscaled thumb — the raw path serves the full-size original
        if is_jellyfin_instance(plex_cfg):
            from util.media_server.jellyfin import build_auth_header

            sep = "&" if "?" in key else "?"
            resp = _requests.get(
                f"{url}{key}{sep}maxWidth=240&quality=90",
                timeout=10,
                headers={"Authorization": build_auth_header(token)},
            )
        elif is_tofa_instance(plex_cfg):
            # Only a title's artwork route resizes; a season's, episode's or collection's image comes as stored
            sized = f"{key}{'&' if '?' in key else '?'}w=240" if key.startswith("/api/v1/artwork/") else key
            resp = _requests.get(f"{url}{sized}", timeout=10, headers={"Authorization": f"Bearer {token}"})
        else:
            transcode = urlencode({"width": 240, "height": 360, "minSize": 1, "upscale": 1, "url": key, "X-Plex-Token": token})
            resp = _requests.get(f"{url}/photo/:/transcode?{transcode}", timeout=10)
            if resp.status_code != 200:
                resp = _requests.get(f"{url}{key}?X-Plex-Token={token}", timeout=10)
        if resp.status_code != 200:
            raise HTTPException(status_code=404, detail="Thumbnail not found.")

        return Response(
            content=resp.content,
            media_type=resp.headers.get("content-type", "image/jpeg"),
            headers={"Cache-Control": "public, max-age=3600"},
        )
    except HTTPException:
        raise
    except Exception as e:
        raise_internal_error("Failed to fetch thumbnail", e)


@router.post("/asset-upload/run-single")
def run_plex_single_manual_upload(
    payload: AssetUploadSingleManualRequest,
    db: Session = Depends(get_db),
) -> AssetUploadStarted:
    """Queue a manual single-poster asset upload, including webhook-style rename/border prep."""
    try:
        _media_type, _title, run_payload, item_label = normalize_single_manual_payload(payload)
        get_required_source_dirs(db, "No source folders available for single upload.")

        job = create_job(
            db,
            job_type=JOB_TYPE_ASSET_UPLOAD_SINGLE,
            message=f"Queued manual single upload for {item_label}",
        )
        job_id = job.id

        log_job_queued(LogTags.UPLOADER, "Single upload", job_id)
        job_queue.submit(
            run_plex_single_manual_background_job_module,
            job_id,
            job_id,
            run_payload,
            db=db,
        )

        return job_started_response(
            job_id,
            f"Manual single upload queued for {item_label}.",
        )

    except HTTPException:
        raise
    except Exception as e:
        raise_internal_error("Failed to start plex single upload", e)


def _load_arr_instances(db: Session, source: str) -> list[Dict[str, str]]:
    """Return configured ``{name, url}`` entries for the given source (radarr/sonarr)."""
    if source not in ("radarr", "sonarr"):
        return []
    setting = get_setting(db, f"{source}_instances")
    if not setting or not setting.value:
        return []
    try:
        instances = json.loads(setting.value)
    except (json.JSONDecodeError, TypeError):
        return []
    if not isinstance(instances, list):
        return []
    valid: list[Dict[str, str]] = []
    for inst in instances:
        if isinstance(inst, dict):
            name = str(inst.get("name", "")).strip()
            url = str(inst.get("url", "")).strip()
            if name:
                valid.append({"name": name, "url": url})
    return valid


def resolve_arr_instance(db: Session, request: Request, parsed: Dict[str, Any]) -> Optional[str]:
    """Resolve the configured Arr instance name that fired this webhook.

    Priority: explicit ``?instance=`` URL token, then the payload's ``instanceName``,
    then its ``applicationUrl`` — each matched against the configured
    ``radarr_instances`` / ``sonarr_instances``. Returns the configured instance name,
    or ``None`` when the event cannot be attributed (treated as unmapped downstream).
    """
    source = str(parsed.get("source") or "").strip().lower()
    configured = _load_arr_instances(db, source)
    if not configured:
        return None

    names_by_lower = {inst["name"].lower(): inst["name"] for inst in configured}
    urls_by_lower = {
        inst["url"].rstrip("/").lower(): inst["name"] for inst in configured if inst["url"]
    }

    token = (request.query_params.get("instance") or "").strip()
    if token:
        if token.lower() in names_by_lower:
            return names_by_lower[token.lower()]
        # An explicit token that matches nothing means the webhook URL in the arr app
        # is stale — typically the instance was renamed here afterwards. Record it so
        # the page can warn, then fall through to payload attribution.
        record_unknown_instance_token(db, token, source)
        log_warning(
            LogTags.UPLOADER,
            f"Webhook ?instance= token '{token}' matches no configured {source} instance — "
            f"update that app's webhook URL from the Asset Upload page (falling back to payload attribution)",
        )

    payload_name = str(parsed.get("instance_name") or "").strip()
    if payload_name and payload_name.lower() in names_by_lower:
        return names_by_lower[payload_name.lower()]

    app_url = str(parsed.get("application_url") or "").strip().rstrip("/").lower()
    if app_url and app_url in urls_by_lower:
        return urls_by_lower[app_url]

    return None


def _queue_webhook_job(db: Session, parsed: Dict[str, Any]) -> Dict[str, Any]:
    """Queue a parsed webhook's upload job. A repeat inside the dedupe window queues nothing;
    a later episode of a season a job is on goes to that job, or gets a job of its own."""
    title = parsed.get("title")
    if is_duplicate_webhook_event(db, parsed, commit=False):
        late = late_webhook_episodes(db, parsed, commit=False)
        if late is None:
            log_info(
                LogTags.UPLOADER,
                f"Skipping duplicate webhook event for {parsed.get('media_type')}: {title}",
                event_type=parsed.get("event_type"),
                source=parsed.get("source"),
            )
            increment_webhook_stat(db, "received", "duplicates")
            return {
                "success": True,
                "queued": False,
                "duplicate": True,
                "message": "Duplicate webhook event ignored.",
            }
        if late == LATE_HANDED:
            names = episode_names(parsed.get("imported_episodes") or [])
            log_info(
                LogTags.UPLOADER,
                f"{title} {names}: a webhook job is on that season already and takes this too",
                event_type=parsed.get("event_type"),
                source=parsed.get("source"),
            )
            increment_webhook_stat(db, "received", "joined")
            return {
                "success": True,
                "queued": False,
                "joined": True,
                "message": f"{names} added to the webhook job on that season.",
            }
    else:
        claim_webhook_season(db, parsed, commit=False)

    media_label = f"{parsed.get('media_type')}: {title}"
    try:
        # Stats and the dedupe record land in create_job's commit, before the job
        # thread starts writing with its own session.
        increment_webhook_stat(db, "received", "queued", queued=True, commit=False)
        job = create_job(
            db,
            job_type=JOB_TYPE_ASSET_UPLOAD_WEBHOOK,
            message=f"Queued webhook upload for {media_label}",
        )
    except Exception:
        # The season's claim goes with whatever else this webhook had not saved yet; one saved already is given back
        db.rollback()
        close_webhook_season(db, parsed, chain=False)
        raise
    job_id = job.id
    webhook_season_job(db, parsed, job_id)

    log_job_queued(LogTags.UPLOADER, "Webhook upload", job_id)
    job_queue.submit(
        run_plex_webhook_background_job_module,
        job_id,
        job_id,
        parsed,
        is_webhook_remove_overlay_label_enabled(db),
        is_webhook_rename_then_upload_enabled(db),
        get_webhook_retry_attempts(db),
        get_webhook_retry_delay_seconds(db),
        db=db,
    )

    return {
        "success": True,
        "queued": True,
        "job_id": job_id,
        "message": f"Webhook upload queued for {media_label}.",
    }


@router.post("/asset-upload/webhook")
@router.post("/plex-upload/webhook", include_in_schema=False)  # the address saved before the page was renamed
def handle_asset_upload_webhook(
    payload: Dict[str, Any],
    request: Request,
    db: Session = Depends(get_db)
) -> Dict[str, Any]:
    """
    Handle ARR webhook and queue single-item asset upload.
    This endpoint is intended for Radarr/Sonarr webhook payloads.

    The path is exempt from the app-password middleware (external callers can't
    send the Bearer token). When a password IS set, the caller must instead
    supply the webhook token via ``?token=`` or the ``X-Webhook-Token`` header.
    """
    try:
        # Each terminal path below counts "received" plus its outcome in a single
        # stats write, so one webhook event costs one commit (SQLite write-lock
        # churn here can starve a long-running job's session).
        if is_password_set(db):
            provided_token = request.query_params.get("token") or request.headers.get("X-Webhook-Token", "")
            if not verify_webhook_token(db, provided_token):
                # Surface the reason in the webhook "last error" field without
                # incrementing a misleading counter (key is intentionally not a stat).
                increment_webhook_stat(
                    db,
                    "received",
                    "auth_rejected",
                    last_error="Rejected webhook: app password is set but the request token is missing or invalid. Use the tokenized webhook URL from the Asset Upload page.",
                )
                log_warning(
                    LogTags.UPLOADER,
                    "Rejected upload webhook: missing/invalid token while app password is set",
                )
                raise HTTPException(
                    status_code=401,
                    detail="Invalid or missing webhook token. An app password is set — use the tokenized webhook URL from the Asset Upload page.",
                )

        if not is_webhook_enabled(db):
            increment_webhook_stat(db, "received", "rejected_disabled", last_error="Webhook disabled")
            raise HTTPException(status_code=403, detail="Upload webhook is disabled. Enable it in Asset Upload settings.")

        parsed = parse_arr_webhook_payload(payload)

        if parsed.get("skip"):
            increment_webhook_stat(db, "received", parsed.get("stat") or "skipped_test")
            if parsed.get("stat") == "skipped_ignored":
                log_info(LogTags.UPLOADER, parsed.get("reason", "Webhook ignored"), event_type=parsed.get("event_type"), source=parsed.get("source"))
            return {
                "success": True,
                "queued": False,
                "message": parsed.get("reason", "Webhook ignored"),
            }

        parsed["arr_instance"] = resolve_arr_instance(db, request, parsed)

        return _queue_webhook_job(db, parsed)

    except ValueError as e:
        increment_webhook_stat(db, "received", "parse_errors", last_error=str(e))
        raise HTTPException(status_code=400, detail=str(e))
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()  # discard any deferred bookkeeping before counting the error
        increment_webhook_stat(db, "received", "internal_errors", last_error=str(e))
        raise_internal_error("Failed processing asset upload webhook", e)


@router.post("/asset-upload/webhook/plex")
@router.post("/plex-upload/webhook/plex", include_in_schema=False)  # the address saved before the page was renamed
def handle_plex_media_server_webhook(
    request: Request,
    payload: str = Form(...),
    db: Session = Depends(get_db)
) -> Dict[str, Any]:
    """
    Handle a Plex webhook (Plex Pass) and queue a single-item upload, so arr-less
    installs get event-driven uploads on library.new. Plex POSTs multipart/form-data
    with the JSON in a ``payload`` field — hence the separate route from the ARR one.

    The path is exempt from the app-password middleware (Plex can't send the Bearer
    token). When a password IS set, the caller must instead supply the webhook token
    via ``?token=`` (Plex webhook URLs can only carry query params).
    """
    try:
        # Same batched stats convention as the arr route: each terminal path counts
        # "received" plus its outcome in a single write
        if is_password_set(db):
            provided_token = request.query_params.get("token") or request.headers.get("X-Webhook-Token", "")
            if not verify_webhook_token(db, provided_token):
                increment_webhook_stat(
                    db,
                    "received",
                    "auth_rejected",
                    last_error="Rejected webhook: app password is set but the request token is missing or invalid. Use the tokenized webhook URL from the Asset Upload page.",
                )
                log_warning(
                    LogTags.UPLOADER,
                    "Rejected Plex webhook: missing/invalid token while app password is set",
                )
                raise HTTPException(
                    status_code=401,
                    detail="Invalid or missing webhook token. An app password is set — use the tokenized webhook URL from the Asset Upload page.",
                )

        if not is_webhook_enabled(db):
            increment_webhook_stat(db, "received", "rejected_disabled", last_error="Webhook disabled")
            raise HTTPException(status_code=403, detail="Upload webhook is disabled. Enable it in Asset Upload settings.")

        try:
            payload_data = json.loads(payload)
        except json.JSONDecodeError:
            raise ValueError("Invalid Plex webhook payload: the 'payload' field is not valid JSON")
        if not isinstance(payload_data, dict):
            raise ValueError("Invalid Plex webhook payload: expected a JSON object")

        parsed = parse_plex_webhook_payload(payload_data)

        if parsed.get("skip"):
            # Non-actionable media-server events (play/pause/scrobble/…), not test pings
            increment_webhook_stat(db, "received", "skipped_ignored")
            return {
                "success": True,
                "queued": False,
                "message": parsed.get("reason", "Webhook ignored"),
            }

        return _queue_webhook_job(db, parsed)

    except ValueError as e:
        increment_webhook_stat(db, "received", "parse_errors", last_error=str(e))
        raise HTTPException(status_code=400, detail=str(e))
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()  # discard any deferred bookkeeping before counting the error
        increment_webhook_stat(db, "received", "internal_errors", last_error=str(e))
        raise_internal_error("Failed processing plex media server webhook", e)


@router.post("/asset-upload/webhook/jellyfin")
@router.post("/plex-upload/webhook/jellyfin", include_in_schema=False)  # the address saved before the page was renamed
async def handle_jellyfin_media_server_webhook(
    request: Request,
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """
    Handle a Jellyfin Webhook-plugin event (Generic destination, Item Added) and
    queue a single-item upload, so arr-less installs get event-driven uploads.
    The body is read raw and parsed as JSON here — the plugin's content-type
    header varies with destination configuration.

    The path is exempt from the app-password middleware. When a password IS set,
    the caller must supply the webhook token via ``?token=`` or an
    ``X-Webhook-Token`` request header on the destination.
    """
    raw = await request.body()
    return await run_in_threadpool(
        _handle_server_webhook, db, request, raw, "Jellyfin", parse_jellyfin_webhook_payload,
        "enable 'Send All Properties' on the Webhook plugin destination",
    )


@router.post("/asset-upload/webhook/tofa")
@router.post("/plex-upload/webhook/tofa", include_in_schema=False)  # the address saved before the page was renamed
async def handle_tofa_media_server_webhook(
    request: Request,
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """
    Handle a Tofa notification (an "Any URL" destination; New movies, New episodes) and
    queue a single-item upload, so arr-less installs get event-driven uploads.

    The path is exempt from the app-password middleware. When a password IS set,
    the caller must supply the webhook token via ``?token=``.
    """
    raw = await request.body()
    return await run_in_threadpool(
        _handle_server_webhook, db, request, raw, "Tofa", parse_tofa_webhook_payload,
        "leave the destination's JSON body empty",
    )


def _handle_server_webhook(
    db: Session, request: Request, raw: bytes, server: str,
    parse: Callable[[Dict[str, Any]], Dict[str, Any]], body_hint: str,
) -> Dict[str, Any]:
    """A Jellyfin or Tofa webhook: a JSON body, read with that server's parser."""
    try:
        # Same batched stats convention as the arr route: each terminal path counts
        # "received" plus its outcome in a single write
        if is_password_set(db):
            provided_token = request.query_params.get("token") or request.headers.get("X-Webhook-Token", "")
            if not verify_webhook_token(db, provided_token):
                increment_webhook_stat(
                    db,
                    "received",
                    "auth_rejected",
                    last_error="Rejected webhook: app password is set but the request token is missing or invalid. Use the tokenized webhook URL from the Asset Upload page.",
                )
                log_warning(
                    LogTags.UPLOADER,
                    f"Rejected {server} webhook: missing/invalid token while app password is set",
                )
                raise HTTPException(
                    status_code=401,
                    detail="Invalid or missing webhook token. An app password is set — use the tokenized webhook URL from the Asset Upload page.",
                )

        if not is_webhook_enabled(db):
            increment_webhook_stat(db, "received", "rejected_disabled", last_error="Webhook disabled")
            raise HTTPException(status_code=403, detail="Upload webhook is disabled. Enable it in Asset Upload settings.")

        try:
            payload_data = json.loads(raw)
        except (json.JSONDecodeError, UnicodeDecodeError):
            log_warning(
                LogTags.UPLOADER,
                f"{server} webhook body failed JSON parse; first 300 bytes: {raw[:300]!r}",
            )
            raise ValueError(f"Invalid {server} webhook payload: the request body is not valid JSON — {body_hint}")
        if not isinstance(payload_data, dict):
            raise ValueError(f"Invalid {server} webhook payload: expected a JSON object")

        parsed = parse(payload_data)

        if parsed.get("skip"):
            # Notification types the user left enabled, or a test message (Tofa has a Test button)
            increment_webhook_stat(db, "received", parsed.get("stat") or "skipped_ignored")
            return {
                "success": True,
                "queued": False,
                "message": parsed.get("reason", "Webhook ignored"),
            }

        return _queue_webhook_job(db, parsed)

    except ValueError as e:
        increment_webhook_stat(db, "received", "parse_errors", last_error=str(e))
        raise HTTPException(status_code=400, detail=str(e))
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()  # discard any deferred bookkeeping before counting the error
        increment_webhook_stat(db, "received", "internal_errors", last_error=str(e))
        raise_internal_error(f"Failed processing {server.lower()} media server webhook", e)


@router.get("/asset-upload/webhook-token")
def get_plex_webhook_token(db: Session = Depends(get_db)) -> WebhookToken:
    """Return the webhook token (generating one on first read) and whether a password is set.

    The token only needs to be included in the webhook URL when an app password
    is configured, but it is always available so the UI can show the secure URL.
    """
    try:
        token = get_or_create_webhook_token(db)
        db.commit()
        return WebhookToken(token=token, password_set=is_password_set(db))
    except Exception as e:
        raise_internal_error("Failed to get plex webhook token", e)


@router.post("/asset-upload/webhook-token/regenerate")
def regenerate_plex_webhook_token(db: Session = Depends(get_db)) -> WebhookTokenReplaced:
    """Generate a fresh webhook token, invalidating the previous one.

    Existing Radarr/Sonarr webhook URLs using the old token must be updated.
    """
    try:
        token = regenerate_webhook_token(db)
        db.commit()
        return WebhookTokenReplaced(success=True, token=token, password_set=is_password_set(db))
    except Exception as e:
        raise_internal_error("Failed to regenerate plex webhook token", e)


@router.get("/asset-upload/webhook-settings")
def get_plex_webhook_settings(db: Session = Depends(get_db)) -> WebhookUploadSettings:
    """Get webhook settings for Plex auto-upload endpoint."""
    try:
        return build_webhook_settings_response(db)
    except Exception as e:
        raise_internal_error("Failed to get plex webhook settings", e)


@router.get("/asset-upload/manual-settings")
def get_plex_manual_settings(db: Session = Depends(get_db)) -> ManualUploadSettings:
    """Get persisted manual run options for the Asset Upload page."""
    try:
        return build_manual_settings_response(db)
    except Exception as e:
        raise_internal_error("Failed to get plex manual settings", e)


@router.post("/asset-upload/manual-settings")
def save_plex_manual_settings(
    payload: PlexManualSettingsRequest,
    db: Session = Depends(get_db),
) -> ManualUploadSettingsSaved:
    """Save persisted manual run options for the Asset Upload page."""
    try:
        upsert_setting(db, SETTING_ASSET_UPLOAD_MANUAL_DRY_RUN, bool_to_setting(payload.dry_run))
        upsert_setting(db, SETTING_ASSET_UPLOAD_MANUAL_REAPPLY, bool_to_setting(payload.reapply))
        upsert_setting(
            db,
            SETTING_ASSET_UPLOAD_MANUAL_REMOVE_OVERLAY_LABEL,
            bool_to_setting(payload.remove_overlay_label),
        )
        upsert_setting(
            db,
            SETTING_ASSET_UPLOAD_MANUAL_RENAME_BEFORE_UPLOAD,
            bool_to_setting(payload.rename_before_upload),
        )
        upsert_setting(
            db,
            SETTING_ASSET_UPLOAD_MANUAL_SYNC_BEFORE_UPLOAD,
            bool_to_setting(payload.sync_before_upload),
        )
        upsert_setting(
            db,
            SETTING_ASSET_UPLOAD_MANUAL_BORDER_BEFORE_UPLOAD,
            bool_to_setting(payload.border_before_upload),
        )
        upsert_setting(db, SETTING_ASSET_UPLOAD_MANUAL_UPLOAD_DELAY_MS, str(max(0, payload.upload_delay_ms)))
        upsert_setting(db, SETTING_ASSET_UPLOAD_ARTWORK, bool_to_setting(payload.upload_artwork))
        upsert_setting(db, SETTING_ASSET_UPLOAD_CARDS, bool_to_setting(payload.upload_cards))
        db.commit()

        return ManualUploadSettingsSaved(success=True, **build_manual_settings_response(db).model_dump())
    except Exception as e:
        db.rollback()
        raise_internal_error("Failed to save plex manual settings", e)


@router.post("/asset-upload/webhook-settings")
def save_plex_webhook_settings(
    payload: PlexWebhookSettingsRequest,
    db: Session = Depends(get_db)
) -> WebhookUploadSettingsSaved:
    """Save webhook settings for Plex auto-upload endpoint."""
    try:
        upsert_setting(db, SETTING_PLEX_WEBHOOK_ENABLED, bool_to_setting(payload.enabled))
        upsert_setting(
            db,
            SETTING_PLEX_WEBHOOK_REMOVE_OVERLAY_LABEL,
            bool_to_setting(payload.remove_overlay_label),
        )
        upsert_setting(db, SETTING_PLEX_WEBHOOK_ARTWORK, bool_to_setting(payload.artwork))
        upsert_setting(db, SETTING_PLEX_WEBHOOK_CARDS, bool_to_setting(payload.cards))
        upsert_setting(
            db,
            SETTING_PLEX_WEBHOOK_RENAME_THEN_UPLOAD,
            bool_to_setting(payload.rename_then_upload),
        )
        upsert_setting(
            db,
            SETTING_PLEX_WEBHOOK_ADOPT_EXISTING_PROCESSED,
            bool_to_setting(payload.adopt_existing_processed),
        )
        upsert_setting(
            db,
            SETTING_PLEX_WEBHOOK_RETRY_ATTEMPTS,
            str(
                coerce_webhook_retry_int(
                    payload.retry_attempts,
                    default=PLEX_WEBHOOK_RETRY_ATTEMPTS,
                    minimum=1,
                    maximum=PLEX_WEBHOOK_RETRY_ATTEMPTS_MAX,
                )
            ),
        )
        upsert_setting(
            db,
            SETTING_PLEX_WEBHOOK_RETRY_DELAY_SECONDS,
            str(
                coerce_webhook_retry_int(
                    payload.retry_delay_seconds,
                    default=PLEX_WEBHOOK_RETRY_DELAY_SECONDS,
                    minimum=1,
                    maximum=PLEX_WEBHOOK_RETRY_DELAY_SECONDS_MAX,
                )
            ),
        )
        upsert_setting(db, SETTING_PLEX_WEBHOOK_UPLOAD_DELAY_MS, str(max(0, payload.upload_delay_ms)))

        db.commit()

        return WebhookUploadSettingsSaved(success=True, **build_webhook_settings_response(db).model_dump())
    except Exception as e:
        db.rollback()
        raise_internal_error("Failed to save plex webhook settings", e)


@router.get("/asset-upload/webhook-stats")
def get_plex_webhook_stats(db: Session = Depends(get_db)) -> WebhookStats:
    """Get webhook processing stats for Plex auto-upload endpoint."""
    try:
        return WebhookStats(**load_webhook_stats(db))
    except Exception as e:
        raise_internal_error("Failed to get plex webhook stats", e)


@router.post("/asset-upload/webhook-stats/reset")
def reset_plex_webhook_stats(db: Session = Depends(get_db)) -> WebhookStatsReset:
    """Reset webhook processing stats back to default values."""
    try:
        return WebhookStatsReset(success=True, **reset_webhook_stats(db))
    except Exception as e:
        db.rollback()
        raise_internal_error("Failed to reset plex webhook stats", e)


@router.post("/asset-upload/webhook-dedupe/clear")
def clear_plex_webhook_dedupe(
    payload: Optional[PlexWebhookDedupeClearRequest] = None,
    db: Session = Depends(get_db),
) -> WebhookDedupeCleared:
    """Clear webhook duplicate suppression cache globally or for one target item."""
    try:
        clear_all = bool(payload.clear_all) if payload else False
        instance = payload.instance if payload else None
        source = payload.source if payload else None
        event_type = payload.event_type if payload else None
        media_type = payload.media_type.strip().lower() if payload and payload.media_type else None
        title = payload.title.strip() if payload and payload.title else None
        year = payload.year if payload else None
        season_number = payload.season_number if payload else None

        if media_type and media_type not in LIBRARY_TYPES:
            raise HTTPException(status_code=400, detail="media_type must be 'movie' or 'show'.")

        if not clear_all and not any([instance, source, event_type, media_type, title, year is not None, season_number is not None]):
            raise HTTPException(
                status_code=400,
                detail="Provide clear_all=true or at least one filter (instance/title/media_type/year/season/source/event_type).",
            )

        return WebhookDedupeCleared(**clear_webhook_dedupe_cache(
            db,
            clear_all=clear_all,
            instance=instance,
            source=source,
            event_type=event_type,
            media_type=media_type,
            title=title,
            year=year,
            season_number=season_number,
        ))
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise_internal_error("Failed to clear webhook dedupe cache", e)


@router.get("/asset-upload/webhook-dedupe/entries")
def get_plex_webhook_dedupe_entries(
    q: str = "",
    media_type: Optional[str] = None,
    limit: int = 25,
    db: Session = Depends(get_db),
) -> WebhookDedupeEntries:
    """Search active webhook duplicate suppression lock entries from database cache."""
    try:
        normalized_media_type = media_type.strip().lower() if isinstance(media_type, str) and media_type.strip() else None
        if normalized_media_type and normalized_media_type not in LIBRARY_TYPES:
            raise HTTPException(status_code=400, detail="media_type must be 'movie' or 'show'.")

        return WebhookDedupeEntries(**search_webhook_dedupe_entries(
            db,
            query=q,
            media_type=normalized_media_type,
            limit=limit,
        ))
    except HTTPException:
        raise
    except Exception as e:
        raise_internal_error("Failed to search webhook dedupe entries", e)


@router.get("/asset-upload/library-override")
def get_asset_upload_library_override_settings(db: Session = Depends(get_db)) -> UploadLibraryOverride:
    """Get Asset Upload page-specific library override settings and global library config."""
    try:
        override = load_asset_upload_library_override(db)
        return build_library_override_response(db, override)
    except Exception as e:
        raise_internal_error("Failed to get asset upload library override settings", e)


@router.post("/asset-upload/library-override")
def save_asset_upload_library_override_settings(
    payload: PlexLibraryOverrideSettingsRequest,
    db: Session = Depends(get_db),
) -> UploadLibraryOverrideSaved:
    """Save Asset Upload page-specific library override settings."""
    try:
        normalized_payload = {
            "enabled": payload.enabled,
            "configs": [item.model_dump() for item in payload.configs],
        }
        upsert_setting(db, SETTING_ASSET_UPLOAD_LIBRARY_OVERRIDE, json.dumps(normalized_payload))
        db.commit()

        return UploadLibraryOverrideSaved(success=True, **build_library_override_response(db, normalized_payload).model_dump())
    except Exception as e:
        db.rollback()
        raise_internal_error("Failed to save asset upload library override settings", e)


@router.get("/asset-upload/upload-cache")
def get_asset_upload_cache(db: Session = Depends(get_db)) -> UploadCacheSummary:
    """Get persisted per-file asset upload cache used for skip logic."""
    try:
        return UploadCacheSummary(**fast_cache_summary(db))
    except Exception as e:
        raise_internal_error("Failed to get asset upload file cache", e)


@router.get("/asset-upload/upload-cache/entries")
def get_asset_upload_cache_entries(
    q: str = "",
    limit: int = 25,
    offset: int = 0,
    db: Session = Depends(get_db),
) -> UploadCachePage:
    """Get a paginated, optionally filtered view of persisted asset upload cache entries."""
    try:
        safe_limit = max(1, min(limit, 200))
        safe_offset = max(0, offset)
        query = q.strip().lower()

        cache = load_asset_upload_file_cache(db)
        summary = cache_summary(cache)
        entries = summary.get("entries", [])

        if query:
            filtered_entries = []
            for entry in entries:
                file_path = str(entry.get("file_path", ""))
                libraries = [str(item) for item in entry.get("uploaded_to_libraries", [])]
                editions = [str(item) for item in entry.get("uploaded_editions", [])]
                media_types = [str(item) for item in entry.get("uploaded_media_types", [])]
                haystack = " ".join([file_path, *libraries, *editions, *media_types]).lower()
                if query in haystack:
                    filtered_entries.append(entry)
        else:
            filtered_entries = entries

        total = len(filtered_entries)
        page_entries = attach_server_labels(db, filtered_entries[safe_offset:safe_offset + safe_limit])

        return UploadCachePage(
            query=q,
            total=total,
            offset=safe_offset,
            limit=safe_limit,
            has_more=safe_offset + len(page_entries) < total,
            entries=page_entries,
        )
    except Exception as e:
        raise_internal_error("Failed to get paginated asset upload file cache entries", e)


@router.post("/asset-upload/upload-cache/clear")
def clear_asset_upload_cache(
    payload: Optional[AssetUploadCacheClearRequest] = None,
    db: Session = Depends(get_db),
) -> UploadCacheCleared:
    """Clear persisted per-file asset upload cache entirely or for one file path."""
    try:
        from models.asset_upload import AssetUploadRecord
        target_file = payload.file_path.strip() if payload and payload.file_path else None

        removed = 0
        if target_file:
            removed = db.query(AssetUploadRecord).filter(AssetUploadRecord.file_path == target_file).delete()
        else:
            removed = db.query(AssetUploadRecord).count()
            db.query(AssetUploadRecord).delete()
        db.commit()

        cache = load_asset_upload_file_cache(db)
        return UploadCacheCleared(**build_cache_clear_response(
            cache,
            removed=removed,
            cleared_file_path=target_file,
        ))
    except Exception as e:
        db.rollback()
        raise_internal_error("Failed to clear asset upload file cache", e)


@router.get("/asset-upload/upload-cache/export")
def export_asset_upload_cache(db: Session = Depends(get_db)) -> Response:
    """Export persisted asset upload cache as downloadable JSON."""
    try:
        cache = load_asset_upload_file_cache(db)
        payload = build_cache_export_payload(cache)
        pretty_json = json.dumps(payload, indent=2, ensure_ascii=False) + "\n"
        return Response(
            content=pretty_json,
            media_type="application/json",
            headers={
                "Content-Disposition": "attachment; filename=asset_upload_cache_export.json"
            },
        )
    except Exception as e:
        raise_internal_error("Failed to export asset upload file cache", e)
