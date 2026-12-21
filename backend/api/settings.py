import json
import traceback
from pathlib import Path
from uuid import uuid4
from fastapi import APIRouter, Depends, HTTPException, UploadFile, File
from sqlalchemy.orm import Session
from typing import Dict, List, Any, Literal
from pydantic import BaseModel
import requests
from database import get_db
from models.setting import Setting, get_setting, upsert_setting
from util.api_models import AnswerModel
from util.library_configs import media_libraries_only
from core.config import Settings, settings as app_settings, running_in_container
from core.logging import LogTags, log_user_action, log_error, log_info, log_warning
from core.app_timezone import get_app_timezone, parse_timezone, set_app_timezone, timezone_names
from core.scheduler import update_schedules
from services.rclone import google_token_problem
from services.arr_upgrader import STATE_KEYS as UPGRADE_STATE_KEYS
from services.tool_profiles import rekey_arr_instances
from services.apprise_notifications import (
    TAG_SPLIT_RE,
    invalid_apprise_url_lines,
    parse_apprise_entries,
    parse_apprise_urls,
    send_apprise_test_notification,
)
from services.discord_notifications import DISCORD_NOTIFICATION_FEATURES
from util.media_types import LIBRARY_TYPES

router = APIRouter(prefix="/api/settings", tags=["settings"])

# ---------------------------------------------------------------------------
# Secret masking
# ---------------------------------------------------------------------------

MASKED_VALUE = "***masked***"

# Plain string setting keys whose values should never be returned in full
SENSITIVE_PLAIN_KEYS: set[str] = {
    "plex_token",
    "google_client_secret",
    "google_token",
    "discord_notifications_webhook_url",
    "apprise_notifications_urls",
    "tmdb_api_key",
    "tvdb_api_key",
    "tvdb_pin",
    "fanart_api_key",
    "gemini_api_key",
    # App password – hash and salt must never leave the backend
    "app_password_hash",
    "app_password_salt",
}

# Setting keys that hold JSON blobs whose inner fields must be masked.
# Maps key -> list of JSON field names inside each element that are sensitive.
SENSITIVE_JSON_KEYS: Dict[str, List[str]] = {
    "plex_instances": ["api_key"],
    "radarr_instances": ["api_key"],
    "sonarr_instances": ["api_key"],
    "maker_tools_monitor_config": ["tmdb_api_key"],
    "discord_notifications_features": ["webhook_url"],
    "apprise_notifications_features": ["urls"],
    "community_discord_identity": ["discord_token"],
}

NON_REVEALABLE_KEYS: set[str] = {
    "app_password_hash",
    "app_password_salt",
}

# ---------------------------------------------------------------------------
# Bulk-settings allowlist
# Only keys in this set can be written via POST /api/settings/bulk.
# All other keys are silently dropped (+ a warning is logged).
# Internal services write directly via upsert_setting() and are not affected.
# ---------------------------------------------------------------------------
BULK_SETTINGS_ALLOWLIST: frozenset = frozenset({
    # Google / Rclone credentials
    "google_client_id",
    "google_client_secret",
    "google_token",
    "google_refresh_token",
    "google_service_account_file",
    # App setup
    "setup_complete",
    "poster_destination",
    "timezone",
    # Media server instances
    "plex_instances",
    "sonarr_instances",
    "radarr_instances",
    "media_server_media_source",
    # Asset Renamer / Unmatched — one library selection + one set of ignore
    # rules shared across posters and every artwork type.
    "unmatched_assets_libraries",
    "unmatched_ignore_root_folders",
    "unmatched_ignore_unmonitored",
    "asset_renamer_libraries",
    "asset_renamer_include",
    "tmdb_api_key",
    # TheTVDB v4 — pin is only needed for user-supported (subscriber) keys
    "tvdb_api_key",
    "tvdb_pin",
    "fanart_api_key",
    "gemini_api_key",
    "apple_artwork_enabled",
    # Border Replacer
    "border_replacer_colors",
    "border_replacer_width",
    "border_replacer_band_width",
    "border_replacer_mode",
    "border_replacer_holidays",
    "border_replacer_remove_borders",
    "border_replacer_season_mode",
    "border_replacer_season_colors",
    "border_replacer_season_width",
    # Border Replacer — main border style / inner effects
    "border_replacer_style",
    "border_replacer_gradient_colors",
    "border_replacer_gradient_direction",
    "border_replacer_overlay_image",
    "border_replacer_overlay_remove_existing",
    "border_replacer_inner_effect",
    "border_replacer_inner_color",
    "border_replacer_inner_opacity",
    "border_replacer_inner_width",
    "border_replacer_fade_width",
    "border_replacer_corner_radius",
    # Border Replacer — season border style / inner effects
    "border_replacer_season_style",
    "border_replacer_season_overlay_image",
    "border_replacer_season_overlay_remove_existing",
    "border_replacer_season_gradient_colors",
    "border_replacer_season_gradient_direction",
    "border_replacer_season_inner_effect",
    "border_replacer_season_inner_color",
    "border_replacer_season_inner_opacity",
    "border_replacer_season_inner_width",
    "border_replacer_season_fade_width",
    "border_replacer_season_corner_radius",
    # Border Replacer — Plex label/genre/collection rules
    "border_replacer_plex_rules",
    "border_replacer_rule_run_types",
    "border_replacer_rule_libraries",
    "auto_run_border",
    # Asset Upload
    "asset_upload_artwork",
    "asset_upload_cards",
    # Asset Cleanup
    "auto_run_cleanup",
    "cleanup_delete_unknown",
    "asset_cleanup_ignore",
    # GDrive storage path
    "gdrive_storage_path",
    "artwork_gdrive_storage_path",
    # PSD export
    "psd_export_folder",
    "psd_image_export_folder",
    "psd_template_path",
    "psd_export_folder_mm2k",
    "psd_image_export_folder_mm2k",
    "psd_template_path_mm2k",
    "psd_open_photopea",
    "psd_photopea_same_tab",
    "psd_poster_fit_border",
    "psd_default_editor",
    "logo_export_folder",
    "artwork_logo_export_folder",
    "background_export_folder",
    "squareart_export_folder",
    "poster_export_folder",
    # Sidebar layout
    "sidebar_config",
    # Community Requests maker preferences
    "idarr_quick_add_community",
    "community_upload_action",
    "idarr_selected_sync_target",
    "request_export_picker",
    # General settings: community styles hidden across the UI
    "hidden_poster_styles",
})

# Job output, caches and the overlay settings: the UI reads them through their own routes, and they are too large for a settings fetch
INTERNAL_SETTING_KEYS: frozenset[str] = frozenset({
    "overlays_config",
    "asset_renamer_stats",
    "asset_renamer_last_output",
    "poster_unmatched_stats",
    "artwork_unmatched_stats",
    "asset_upload_stats",
    "maker_tools_monitor_status_cache",
    "maker_tools_monitor_last_result",
    "maker_tools_monitor_quiet",
    "maker_tools_idarr_ignored_titles",
    "poster_collection_tmdb_cache",
    "plex_webhook_dedupe_cache",
    "plex_webhook_season_jobs",
    "plex_webhook_stats",
    "poster_cleanup_stats",
    "unmatched_last_stats",
    *UPGRADE_STATE_KEYS,
})


def _mask_settings_payload(payload: Dict[str, str]) -> Dict[str, str]:
    """Return a copy of the settings dict with sensitive values replaced."""
    result: Dict[str, str] = {}
    for key, value in payload.items():
        if key in SENSITIVE_PLAIN_KEYS:
            result[key] = MASKED_VALUE if value else value
        elif key in SENSITIVE_JSON_KEYS:
            sensitive_fields = SENSITIVE_JSON_KEYS[key]
            try:
                parsed = json.loads(value)
                if isinstance(parsed, list):
                    for item in parsed:
                        if isinstance(item, dict):
                            for field in sensitive_fields:
                                if item.get(field):
                                    item[field] = MASKED_VALUE
                elif isinstance(parsed, dict):
                    # flat dict, or a dict of per-feature dicts
                    for target in [parsed, *(v for v in parsed.values() if isinstance(v, dict))]:
                        for field in sensitive_fields:
                            if target.get(field):
                                target[field] = MASKED_VALUE
                result[key] = json.dumps(parsed)
            except (json.JSONDecodeError, TypeError):
                result[key] = value
        else:
            result[key] = value
    return result


def _unmask_setting_value(key: str, incoming_value: str, db: Session) -> str:
    """
    Before saving, if the incoming value (or a field within it) is the masked
    placeholder, restore the real value stored in the database so that the
    actual secret is never overwritten with the placeholder string.
    """
    if key in SENSITIVE_PLAIN_KEYS:
        if incoming_value == MASKED_VALUE:
            existing = get_setting(db, key)
            return existing.value if existing and existing.value else incoming_value
        return incoming_value

    if key in SENSITIVE_JSON_KEYS:
        sensitive_fields = SENSITIVE_JSON_KEYS[key]
        try:
            incoming_parsed = json.loads(incoming_value)
        except (json.JSONDecodeError, TypeError):
            return incoming_value

        # Detect whether any sensitive field is masked
        has_masked = False
        if isinstance(incoming_parsed, list):
            for item in incoming_parsed:
                if isinstance(item, dict) and any(item.get(f) == MASKED_VALUE for f in sensitive_fields):
                    has_masked = True
                    break
        elif isinstance(incoming_parsed, dict):
            if any(incoming_parsed.get(f) == MASKED_VALUE for f in sensitive_fields):
                has_masked = True

        if not has_masked:
            return incoming_value

        # Load existing DB value and restore masked fields
        existing_setting = get_setting(db, key)
        if not existing_setting or not existing_setting.value:
            return incoming_value

        try:
            existing_parsed = json.loads(existing_setting.value)
        except (json.JSONDecodeError, TypeError):
            return incoming_value

        if isinstance(incoming_parsed, list) and isinstance(existing_parsed, list):
            # Build a lookup by `name` field so order changes are handled safely.
            # URL is the fallback identity: a renamed instance keeps its URL, and
            # without it a rename would replace the masked key with "".
            existing_by_name = {
                item.get("name", ""): item for item in existing_parsed if isinstance(item, dict)
            }
            existing_by_url = {}
            for item in existing_parsed:
                if isinstance(item, dict) and str(item.get("url") or "").strip():
                    existing_by_url.setdefault(str(item.get("url")).strip().rstrip("/").lower(), item)
            for item in incoming_parsed:
                if not isinstance(item, dict):
                    continue
                existing_item = existing_by_name.get(item.get("name", ""))
                if existing_item is None:
                    url = str(item.get("url") or "").strip().rstrip("/").lower()
                    existing_item = existing_by_url.get(url, {}) if url else {}
                for field in sensitive_fields:
                    if item.get(field) == MASKED_VALUE:
                        item[field] = existing_item.get(field, "")
        elif isinstance(incoming_parsed, dict) and isinstance(existing_parsed, dict):
            for field in sensitive_fields:
                if incoming_parsed.get(field) == MASKED_VALUE:
                    incoming_parsed[field] = existing_parsed.get(field, "")

        return json.dumps(incoming_parsed)

    return incoming_value


# ---------------------------------------------------------------------------
# Plex instance rename/removal migration
# Several settings key Plex library selections by the instance's display NAME:
#   - plex_library_config / asset_upload_library_override: [{instance_name, libraries}]
#   - asset_upload_instance_library_map: values reference {"plex_instance": <name>}
#   - "<name>:<library key>" string lists (renamer/unmatched/border rule selections)
# Renaming a server in Media Servers would orphan all of them (stale old-name entries
# plus silently-detached selections), so saving plex_instances migrates them here.
# ---------------------------------------------------------------------------

PLEX_PREFIXED_LIBRARY_SETTINGS = (
    "asset_renamer_libraries",
    "unmatched_assets_libraries",
    "border_replacer_rule_libraries",
)

# Saved library picks that a server added later is missing from.
NEW_SERVER_LIBRARY_SETTINGS = ("asset_renamer_libraries", "unmatched_assets_libraries")


def _normalize_instance_url(url: Any) -> str:
    return str(url or "").strip().rstrip("/").lower()


def _instance_names(instances: List[Any]) -> set[str]:
    return {
        str(item.get("name", "")).strip()
        for item in instances
        if isinstance(item, dict) and str(item.get("name", "")).strip()
    }


def _detect_instance_renames(old_instances: List[Any], new_instances: List[Any]) -> Dict[str, str]:
    """Map old name -> new name for instances whose URL is unchanged but name differs.
    A URL shared by multiple instances on either side is ambiguous and skipped, as is a
    name swap/reuse (old name still configured, or new name previously configured)."""
    def by_url(instances: List[Any]) -> Dict[str, List[Dict[str, Any]]]:
        grouped: Dict[str, List[Dict[str, Any]]] = {}
        for item in instances:
            if isinstance(item, dict) and _normalize_instance_url(item.get("url")):
                grouped.setdefault(_normalize_instance_url(item.get("url")), []).append(item)
        return grouped

    old_by_url = by_url(old_instances)
    new_by_url = by_url(new_instances)
    old_names = _instance_names(old_instances)
    new_names = _instance_names(new_instances)

    renames: Dict[str, str] = {}
    for url, new_items in new_by_url.items():
        old_items = old_by_url.get(url)
        if not old_items or len(old_items) != 1 or len(new_items) != 1:
            continue
        old_name = str(old_items[0].get("name", "")).strip()
        new_name = str(new_items[0].get("name", "")).strip()
        if not old_name or not new_name or old_name == new_name:
            continue
        if old_name in new_names or new_name in old_names:
            continue
        renames[old_name] = new_name
    return renames


def _rekey_library_configs(
    configs: List[Any], renames: Dict[str, str], valid_names: set[str]
) -> List[Dict[str, Any]]:
    """Apply renames to a [{instance_name, ...}] list, then drop entries that don't match
    any configured instance. If a config already exists under the new name (user re-saved
    libraries after renaming), that newer config wins and the old-name one is dropped."""
    existing_names = {
        str(cfg.get("instance_name", "")).strip() for cfg in configs if isinstance(cfg, dict)
    }
    result: List[Dict[str, Any]] = []
    for cfg in configs:
        if not isinstance(cfg, dict):
            continue
        name = str(cfg.get("instance_name", "")).strip()
        target = renames.get(name)
        if target and target not in existing_names:
            cfg = {**cfg, "instance_name": target}
            name = target
        if name in valid_names:
            result.append(cfg)
    return result


def _load_json_setting_value(db: Session, key: str) -> Any:
    setting = get_setting(db, key)
    if not setting or not setting.value:
        return None
    try:
        return json.loads(setting.value)
    except (json.JSONDecodeError, TypeError):
        return None


def _select_new_server_libraries(db: Session, instance_name: str, libraries: List[Any]) -> None:
    """A server's first library config switches its enabled movie/show libraries on in the
    Asset Renamer and Unmatched picks. A pick never saved already covers every library, and
    one that still holds this server's libraries (removed, then added again) is kept."""
    listed = [lib for lib in libraries if isinstance(lib, dict)]
    known = {f"{instance_name}:{lib.get('key')}" for lib in listed}
    keys = [
        f"{instance_name}:{lib.get('key')}" for lib in listed
        if lib.get("enabled") and lib.get("type") in (*LIBRARY_TYPES, None)
    ]
    changed = False
    for setting_key in NEW_SERVER_LIBRARY_SETTINGS:
        selection = _load_json_setting_value(db, setting_key)
        if not keys or not isinstance(selection, list) or known & {str(item) for item in selection}:
            continue
        upsert_setting(db, setting_key, json.dumps([*selection, *keys]))
        changed = True
    if changed:
        log_info(LogTags.API, f"New media server '{instance_name}': its libraries are switched on for the Asset Renamer and Unmatched")


def _sync_plex_name_keyed_settings(db: Session, new_instances_json: str) -> None:
    """Called when plex_instances is being saved (before the upsert). Migrates renamed
    instances across every name-keyed setting and prunes the library configs of removed ones."""
    try:
        new_instances = json.loads(new_instances_json)
    except (json.JSONDecodeError, TypeError):
        return
    if not isinstance(new_instances, list):
        return

    old_instances = _load_json_setting_value(db, "plex_instances")
    if not isinstance(old_instances, list):
        old_instances = []

    renames = _detect_instance_renames(old_instances, new_instances)
    valid_names = _instance_names(new_instances)
    for old_name, new_name in renames.items():
        log_info(
            LogTags.API,
            f"Media server instance renamed '{old_name}' -> '{new_name}'; migrating library selections",
        )

    # plex_library_config: [{instance_name, libraries}]
    configs = _load_json_setting_value(db, "plex_library_config")
    if isinstance(configs, list):
        rekeyed = _rekey_library_configs(configs, renames, valid_names)
        if rekeyed != configs:
            dropped = len(configs) - len(rekeyed)
            if dropped:
                log_info(LogTags.API, f"Pruned {dropped} stale media server library config entr{'y' if dropped == 1 else 'ies'}")
            upsert_setting(db, "plex_library_config", json.dumps(rekeyed))

    # asset_upload_library_override: {"enabled": bool, "configs": [{instance_name, ...}]}
    override = _load_json_setting_value(db, "asset_upload_library_override")
    if isinstance(override, dict) and isinstance(override.get("configs"), list):
        rekeyed = _rekey_library_configs(override["configs"], renames, valid_names)
        if rekeyed != override["configs"]:
            upsert_setting(
                db,
                "asset_upload_library_override",
                json.dumps({**override, "configs": rekeyed}),
            )

    # asset_upload_instance_library_map: {"<arr>": [{plex_instance, library_key}]}. Rename only: a removed server's entries are ignored until it is re-added.
    routing = _load_json_setting_value(db, "asset_upload_instance_library_map")
    if renames and isinstance(routing, dict):
        new_routing: Dict[str, List[Dict[str, Any]]] = {}
        for arr_name, entries in routing.items():
            if not isinstance(entries, list):
                continue
            kept = []
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                plex_name = str(entry.get("plex_instance", "")).strip()
                kept.append({**entry, "plex_instance": renames.get(plex_name, plex_name)})
            if kept:
                new_routing[arr_name] = kept
        if new_routing != routing:
            upsert_setting(db, "asset_upload_instance_library_map", json.dumps(new_routing))

    # plex_metadata_paths: {instance name: Metadata folder}; a removed server's path goes with it.
    metadata_paths = _load_json_setting_value(db, "plex_metadata_paths")
    if isinstance(metadata_paths, dict):
        rekeyed_paths = {renames.get(name, name): path for name, path in metadata_paths.items()
                         if renames.get(name, name) in valid_names and (name not in renames or renames[name] not in metadata_paths)}
        if rekeyed_paths != metadata_paths:
            upsert_setting(db, "plex_metadata_paths", json.dumps(rekeyed_paths))
    # "<name>:<library key>" selections: rename only, like the routing map above.
    if renames:
        overlays = _load_json_setting_value(db, "overlays_config")
        if isinstance(overlays, dict):
            rewritten_overlays = _rename_overlay_libraries(overlays, renames)
            if rewritten_overlays != overlays:
                upsert_setting(db, "overlays_config", json.dumps(rewritten_overlays))
        for key in PLEX_PREFIXED_LIBRARY_SETTINGS:
            selection = _load_json_setting_value(db, key)
            if not isinstance(selection, list):
                continue
            rewritten: List[str] = []
            seen: set[str] = set()
            for item in selection:
                value = str(item)
                prefix, sep, rest = value.partition(":")
                if sep and prefix in renames:
                    value = f"{renames[prefix]}:{rest}"
                if value not in seen:
                    seen.add(value)
                    rewritten.append(value)
            if rewritten != selection:
                upsert_setting(db, key, json.dumps(rewritten))


def _rename_overlay_libraries(config: Dict[str, Any], renames: Dict[str, str]) -> Dict[str, Any]:
    """The overlays config with its "<name>:<library key>" picks (the feature's own list and each
    overlay's) following a renamed server."""
    def rewrite(values: Any) -> List[str]:
        out: List[str] = []
        for item in values if isinstance(values, list) else []:
            prefix, sep, rest = str(item).partition(":")
            value = f"{renames[prefix]}:{rest}" if sep and prefix in renames else str(item)
            if value not in out:
                out.append(value)
        return out

    out = {**config, "libraries": rewrite(config.get("libraries"))}
    types = config.get("types") if isinstance(config.get("types"), dict) else {}
    out["types"] = {
        key: {**tcfg, "overlays": [{**o, "libraries": rewrite(o.get("libraries"))} if isinstance(o, dict) else o for o in tcfg.get("overlays") or []]}
        if isinstance(tcfg, dict) else tcfg
        for key, tcfg in types.items()
    }
    return out


def _rekey_tool_schedules(db: Session, tool_id: str, renames: Dict[str, str]) -> List[str]:
    """Tools schedules limited to a renamed instance follow it. Returns the names of the
    schedules changed; the caller commits and rebuilds the scheduler."""
    from models.schedule import Schedule

    changed: List[str] = []
    for row in db.query(Schedule).filter(Schedule.job_type == "tools").all():
        try:
            cfg = json.loads(row.job_config) if row.job_config else {}
        except (json.JSONDecodeError, TypeError):
            continue
        if not isinstance(cfg, dict) or cfg.get("tool_id") != tool_id or cfg.get("instance") not in renames:
            continue
        cfg["instance"] = renames[cfg["instance"]]
        row.job_config = json.dumps(cfg)
        changed.append(str(row.name))
    if changed:
        db.flush()
        log_info(LogTags.API, f"Arr instance renamed; schedule(s) {', '.join(changed)} follow the new name")
    return changed


def _sync_arr_name_keyed_settings(db: Session, setting_key: str, new_instances_json: str) -> bool:
    """Called when radarr_instances/sonarr_instances is being saved (before the upsert).
    The Asset Upload routing map, the arr tools' profiles and the schedules limited to one
    instance are keyed by arr instance NAME, so a renamed instance gets them re-keyed. Rows for
    removed instances are left alone — they're not shown in the UI, inert at runtime, and revive
    if the instance is re-added. Returns True when a schedule changed (the scheduler needs a rebuild)."""
    try:
        new_instances = json.loads(new_instances_json)
    except (json.JSONDecodeError, TypeError):
        return False
    if not isinstance(new_instances, list):
        return False
    old_instances = _load_json_setting_value(db, setting_key)
    if not isinstance(old_instances, list):
        return False

    renames = _detect_instance_renames(old_instances, new_instances)
    if not renames:
        return False

    # The arr tools' profiles hold settings per instance name; settings already saved under
    # the new name win, as with the routing map below.
    schedules_changed = False
    for tool in ("rename", "upgrade"):
        tool_id = f"{setting_key.removesuffix('_instances')}_{tool}"
        moved = rekey_arr_instances(db, tool_id, renames)
        if moved:
            log_info(LogTags.API, f"Arr instance renamed; migrating the {tool} tool settings of {', '.join(moved)}")
        schedules_changed = bool(_rekey_tool_schedules(db, tool_id, renames)) or schedules_changed

    routing = _load_json_setting_value(db, "asset_upload_instance_library_map")
    if not isinstance(routing, dict):
        return schedules_changed
    new_routing: Dict[str, Any] = {}
    for arr_name, entries in routing.items():
        target = renames.get(arr_name)
        if target is None:
            new_routing[arr_name] = entries
        elif target in routing:
            # Routing was already re-configured under the new name — that row wins.
            continue
        else:
            log_info(
                LogTags.API,
                f"Arr instance renamed '{arr_name}' -> '{target}'; migrating Asset Upload routing",
            )
            new_routing[target] = entries
    if new_routing != routing:
        upsert_setting(db, "asset_upload_instance_library_map", json.dumps(new_routing))
    return schedules_changed


def cleanup_stale_plex_name_keys(db: Session) -> None:
    """Startup cleanup for installs that renamed a Plex server before renames were
    migrated: re-runs the prune against the currently configured instances (no rename
    to detect, so this only drops orphaned entries). No-op when no instances are
    configured, so a pre-setup install never has its configs wiped. Does not commit."""
    setting = get_setting(db, "plex_instances")
    if not setting or not setting.value:
        return
    instances = _load_json_setting_value(db, "plex_instances")
    if not isinstance(instances, list) or not _instance_names(instances):
        return
    _sync_plex_name_keyed_settings(db, setting.value)


class SaveLibraryConfigRequest(BaseModel):
    instance_name: str
    libraries: List[Dict[str, Any]]


class SavedLibrary(AnswerModel):
    title: str
    key: int | str  # a Plex key that is all digits is a number, every other key is text
    type: Literal[*LIBRARY_TYPES] | None = None  # a row saved before types were kept has none
    enabled: bool


class SavedLibraryConfig(BaseModel):
    instance_name: str
    libraries: List[SavedLibrary]


class SavedLibraryConfigs(BaseModel):
    configs: List[SavedLibraryConfig]


class LibraryConfigSaved(BaseModel):
    message: str
    instance: str


class RevealSensitiveSettingRequest(BaseModel):
    setting_key: str
    field: str | None = None
    instance_name: str | None = None
    index: int | None = None


class SensitiveSettingRevealed(BaseModel):
    setting_key: str
    field: str | None  # the field read, for a setting that holds JSON
    instance_name: str | None  # the entry read, for a setting that holds entries by name
    value: str


class SettingsSaved(BaseModel):
    message: str
    count: int


class NotificationSettingsSaved(BaseModel):
    message: str


class NotificationTestSent(BaseModel):
    success: Literal[True]
    message: str


class DiscordNotificationFeatureConfig(AnswerModel):
    enabled: bool = False
    on_success: bool = True
    on_error: bool = True
    include_summary: bool = True
    include_details: bool = True
    webhook_url: str = ""
    mention: str = ""
    mention_on_error: bool = True
    mention_on_success: bool = False
    mention_on_info: bool = False


class DiscordNotificationConfigRequest(BaseModel):
    enabled: bool = False
    webhook_url: str = ""
    mention: str = ""
    mention_on_error: bool = True
    mention_on_success: bool = False
    mention_on_info: bool = False
    features: Dict[str, DiscordNotificationFeatureConfig]


class DiscordNotificationSettings(BaseModel):
    enabled: bool
    webhook_url: str  # the mask when one is saved
    mention: str
    mention_on_error: bool
    mention_on_success: bool
    mention_on_info: bool
    features: Dict[str, DiscordNotificationFeatureConfig]


def _default_discord_features() -> Dict[str, Dict[str, Any]]:
    return {
        key: DiscordNotificationFeatureConfig().model_dump()
        for key in DISCORD_NOTIFICATION_FEATURES
    }


def _normalize_discord_features(features: Dict[str, Any] | None) -> Dict[str, Dict[str, Any]]:
    normalized = _default_discord_features()
    if not isinstance(features, dict):
        return normalized

    for key in DISCORD_NOTIFICATION_FEATURES:
        candidate = features.get(key)
        if isinstance(candidate, BaseModel):
            candidate = candidate.model_dump()
        elif hasattr(candidate, "dict") and callable(getattr(candidate, "dict")):
            candidate = candidate.dict()
        if not isinstance(candidate, dict):
            continue
        normalized_candidate: Dict[str, Any] | None = None
        try:
            normalized_candidate = DiscordNotificationFeatureConfig(**candidate).model_dump()
        except Exception:
            normalized_candidate = None
        if normalized_candidate is None:
            continue
        normalized[key] = normalized_candidate

    return normalized


def _is_valid_discord_webhook(webhook_url: str) -> bool:
    trimmed = webhook_url.strip()
    return trimmed.startswith("https://discord.com/api/webhooks/") or trimmed.startswith(
        "https://discordapp.com/api/webhooks/"
    )


def _mask_webhook(webhook_url: str) -> str:
    trimmed = webhook_url.strip()
    if len(trimmed) <= 12:
        return "***"
    return f"{trimmed[:8]}...{trimmed[-4:]}"


@router.get("/notifications/discord")
def get_discord_notification_config(db: Session = Depends(get_db)) -> DiscordNotificationSettings:
    """Get Discord notification configuration and per-feature toggles."""
    enabled_raw = get_setting(db, "discord_notifications_enabled")
    webhook_raw = get_setting(db, "discord_notifications_webhook_url")
    features_raw = get_setting(db, "discord_notifications_features")
    mention_raw = get_setting(db, "discord_notifications_mention")
    mention_on_error_raw = get_setting(db, "discord_notifications_mention_on_error")
    mention_on_success_raw = get_setting(db, "discord_notifications_mention_on_success")
    mention_on_info_raw = get_setting(db, "discord_notifications_mention_on_info")

    enabled = (
        enabled_raw.value.strip().lower() == "true"
        if enabled_raw and enabled_raw.value is not None
        else False
    )
    webhook_url = webhook_raw.value if webhook_raw and webhook_raw.value else ""
    mention = mention_raw.value.strip() if mention_raw and mention_raw.value else ""
    mention_on_error = (
        mention_on_error_raw.value.strip().lower() != "false"
        if mention_on_error_raw and mention_on_error_raw.value
        else True
    )
    mention_on_success = (
        mention_on_success_raw.value.strip().lower() == "true"
        if mention_on_success_raw and mention_on_success_raw.value
        else False
    )
    mention_on_info = (
        mention_on_info_raw.value.strip().lower() == "true"
        if mention_on_info_raw and mention_on_info_raw.value
        else False
    )

    features: Dict[str, Any] | None = None
    if features_raw and features_raw.value:
        try:
            parsed = json.loads(features_raw.value)
            if isinstance(parsed, dict):
                features = parsed
        except json.JSONDecodeError:
            log_warning(LogTags.API, "Invalid JSON for discord_notifications_features; using defaults")

    return DiscordNotificationSettings(
        enabled=enabled,
        webhook_url=MASKED_VALUE if webhook_url else webhook_url,
        mention=mention,
        mention_on_error=mention_on_error,
        mention_on_success=mention_on_success,
        mention_on_info=mention_on_info,
        features={
            fkey: DiscordNotificationFeatureConfig(**{
                **fval,
                "webhook_url": MASKED_VALUE if fval.get("webhook_url") else fval.get("webhook_url", ""),
            })
            for fkey, fval in _normalize_discord_features(features).items()
        },
    )


@router.post("/notifications/discord")
def save_discord_notification_config(
    payload: DiscordNotificationConfigRequest,
    db: Session = Depends(get_db),
) -> NotificationSettingsSaved:
    """Save Discord notification configuration and per-feature preferences."""
    webhook_url = payload.webhook_url.strip()

    # If the client sent back the masked placeholder, restore the real value from DB
    if webhook_url == MASKED_VALUE:
        existing = get_setting(db, "discord_notifications_webhook_url")
        webhook_url = existing.value.strip() if existing and existing.value else ""

    if payload.enabled and not webhook_url:
        raise HTTPException(status_code=400, detail="Discord webhook URL is required when notifications are enabled")

    if webhook_url and not _is_valid_discord_webhook(webhook_url):
        raise HTTPException(status_code=400, detail="Discord webhook URL must start with https://discord.com/api/webhooks/")

    features = _normalize_discord_features(payload.features)

    # Restore masked per-feature webhook URLs from the database
    existing_features_setting = get_setting(db, "discord_notifications_features")
    existing_features: Dict[str, Any] = {}
    if existing_features_setting and existing_features_setting.value:
        try:
            parsed_existing = json.loads(existing_features_setting.value)
            if isinstance(parsed_existing, dict):
                existing_features = parsed_existing
        except json.JSONDecodeError:
            pass

    for fkey, fval in features.items():
        fwh = fval.get("webhook_url", "")
        if fwh == MASKED_VALUE:
            old_webhook = existing_features.get(fkey, {}).get("webhook_url", "")
            fval["webhook_url"] = old_webhook
        elif fwh and not _is_valid_discord_webhook(fwh):
            raise HTTPException(
                status_code=400,
                detail=f"Invalid Discord webhook URL for feature '{fkey}'",
            )
        else:
            fval["webhook_url"] = fwh.strip() if fwh else ""

    upsert_setting(db, "discord_notifications_enabled", "true" if payload.enabled else "false")
    upsert_setting(db, "discord_notifications_webhook_url", webhook_url)
    upsert_setting(db, "discord_notifications_mention", payload.mention.strip())
    upsert_setting(db, "discord_notifications_mention_on_error", "true" if payload.mention_on_error else "false")
    upsert_setting(db, "discord_notifications_mention_on_success", "true" if payload.mention_on_success else "false")
    upsert_setting(db, "discord_notifications_mention_on_info", "true" if payload.mention_on_info else "false")
    upsert_setting(db, "discord_notifications_features", json.dumps(features))

    try:
        db.commit()
        log_user_action(
            "Updated Discord notification settings",
            enabled=payload.enabled,
            webhook=_mask_webhook(webhook_url) if webhook_url else "",
        )
        log_info(LogTags.API, "Discord notification settings saved")
        return NotificationSettingsSaved(message="Discord notification settings saved")
    except Exception as e:
        db.rollback()
        log_error(LogTags.API, f"Failed to save Discord notification settings: {e}\n{traceback.format_exc()}")
        raise HTTPException(status_code=500, detail="Failed to save Discord notification settings")


@router.post("/notifications/discord/test")
def test_discord_notification(
    payload: DiscordNotificationConfigRequest,
    db: Session = Depends(get_db),
) -> NotificationTestSent:
    """Send a test Discord notification to validate webhook settings."""
    webhook_url = payload.webhook_url.strip()

    # If the client sent back the masked placeholder, restore the real value from DB
    if webhook_url == MASKED_VALUE:
        existing = get_setting(db, "discord_notifications_webhook_url")
        webhook_url = existing.value.strip() if existing and existing.value else ""

    if not webhook_url:
        raise HTTPException(status_code=400, detail="Discord webhook URL is required")
    if not _is_valid_discord_webhook(webhook_url):
        raise HTTPException(status_code=400, detail="Discord webhook URL must start with https://discord.com/api/webhooks/")

    enabled_features = [name for name, cfg in _normalize_discord_features(payload.features).items() if cfg.get("enabled")]

    discord_payload = {
        "username": "PosterFlow",
        "embeds": [
            {
                "title": "PosterFlow Discord Notifications Test",
                "description": "Your webhook is configured correctly.",
                "color": 0x64B5F6,
                "fields": [
                    {
                        "name": "Notifications Enabled",
                        "value": "Yes" if payload.enabled else "No",
                        "inline": True,
                    },
                    {
                        "name": "Enabled Features",
                        "value": ", ".join(enabled_features) if enabled_features else "None selected",
                        "inline": False,
                    },
                ],
            }
        ],
    }

    try:
        response = requests.post(webhook_url, json=discord_payload, timeout=10)
    except requests.RequestException as e:
        log_error(LogTags.API, f"Discord test notification request failed: {e}")
        raise HTTPException(status_code=502, detail="Failed to send Discord test notification")

    if response.status_code not in (200, 204):
        detail = response.text.strip() or "Discord rejected the webhook payload"
        log_warning(
            LogTags.API,
            "Discord test notification failed",
            status_code=response.status_code,
            webhook=_mask_webhook(webhook_url),
        )
        raise HTTPException(status_code=400, detail=f"Discord webhook returned {response.status_code}: {detail}")

    return NotificationTestSent(success=True, message="Discord test notification sent successfully")


# ---------------------------------------------------------------------------
# Apprise notifications
# ---------------------------------------------------------------------------


class AppriseNotificationFeatureConfig(AnswerModel):
    enabled: bool = False
    on_success: bool = True
    on_error: bool = True
    include_summary: bool = True
    include_details: bool = True
    urls: str = ""
    tags: str = ""


class AppriseNotificationConfigRequest(BaseModel):
    enabled: bool = False
    urls: str = ""
    features: Dict[str, AppriseNotificationFeatureConfig]


class AppriseNotificationSettings(BaseModel):
    enabled: bool
    urls: str  # the mask when any are saved
    features: Dict[str, AppriseNotificationFeatureConfig]


def _normalize_apprise_features(features: Dict[str, Any] | None) -> Dict[str, Dict[str, Any]]:
    normalized = {key: AppriseNotificationFeatureConfig().model_dump() for key in DISCORD_NOTIFICATION_FEATURES}
    if not isinstance(features, dict):
        return normalized

    for key in DISCORD_NOTIFICATION_FEATURES:
        candidate = features.get(key)
        if isinstance(candidate, BaseModel):
            candidate = candidate.model_dump()
        if not isinstance(candidate, dict):
            continue
        try:
            normalized[key] = AppriseNotificationFeatureConfig(**candidate).model_dump()
        except Exception:
            continue

    return normalized


def _load_json_dict_setting(db: Session, key: str) -> Dict[str, Any]:
    raw = get_setting(db, key)
    if not raw or not raw.value:
        return {}
    try:
        parsed = json.loads(raw.value)
    except json.JSONDecodeError:
        log_warning(LogTags.API, f"Invalid JSON for {key}; using defaults")
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _resolve_apprise_urls(db: Session, incoming: str, *, feature_key: str | None = None) -> str:
    # the client echoes the mask for untouched secrets; restore the stored text
    if incoming.strip() != MASKED_VALUE:
        return incoming.strip()
    if feature_key is None:
        existing = get_setting(db, "apprise_notifications_urls")
        return existing.value.strip() if existing and existing.value else ""
    stored = _load_json_dict_setting(db, "apprise_notifications_features").get(feature_key)
    return str(stored.get("urls") or "").strip() if isinstance(stored, dict) else ""


def _reject_bad_apprise_urls(raw: str, *, label: str) -> None:
    bad_lines = invalid_apprise_url_lines(raw)
    if bad_lines:
        raise HTTPException(status_code=400, detail=f"{label}: line {bad_lines[0]} is not a valid Apprise URL")


def _reject_unmatched_apprise_tags(feature_key: str, feature: Dict[str, Any], *, global_urls: str) -> None:
    # an enabled feature whose tags no URL carries would never deliver; "always" URLs get everything
    wanted = set(TAG_SPLIT_RE.split(str(feature.get("tags") or "").strip())) - {""}
    if not wanted or not feature.get("enabled"):
        return
    entries = parse_apprise_entries(feature.get("urls")) or parse_apprise_entries(global_urls)
    carried = {tag for _, tags in entries for tag in tags}
    if entries and not (wanted & carried) and "always" not in carried:
        raise HTTPException(
            status_code=400,
            detail=f"Tags for '{feature_key}' match no Apprise URL: {', '.join(sorted(wanted))}",
        )


@router.get("/notifications/apprise")
def get_apprise_notification_config(db: Session = Depends(get_db)) -> AppriseNotificationSettings:
    """Get Apprise notification configuration with every URL list masked."""
    enabled_raw = get_setting(db, "apprise_notifications_enabled")
    urls_raw = get_setting(db, "apprise_notifications_urls")
    enabled = (
        enabled_raw.value.strip().lower() == "true"
        if enabled_raw and enabled_raw.value is not None
        else False
    )
    urls = urls_raw.value if urls_raw and urls_raw.value else ""
    features = _normalize_apprise_features(_load_json_dict_setting(db, "apprise_notifications_features"))
    return AppriseNotificationSettings(
        enabled=enabled,
        urls=MASKED_VALUE if urls else "",
        features={
            fkey: AppriseNotificationFeatureConfig(**{**fval, "urls": MASKED_VALUE if fval.get("urls") else ""})
            for fkey, fval in features.items()
        },
    )


@router.post("/notifications/apprise")
def save_apprise_notification_config(
    payload: AppriseNotificationConfigRequest,
    db: Session = Depends(get_db),
) -> NotificationSettingsSaved:
    """Save Apprise notification configuration and per-feature preferences."""
    urls = _resolve_apprise_urls(db, payload.urls)
    if payload.enabled and not parse_apprise_urls(urls):
        raise HTTPException(status_code=400, detail="Add at least one Apprise URL when notifications are enabled")
    _reject_bad_apprise_urls(urls, label="Apprise URLs")

    features = _normalize_apprise_features(payload.features)
    for fkey, fval in features.items():
        fval["urls"] = _resolve_apprise_urls(db, str(fval.get("urls") or ""), feature_key=fkey)
        fval["tags"] = str(fval.get("tags") or "").strip()
        _reject_bad_apprise_urls(fval["urls"], label=f"Apprise URLs for '{fkey}'")
        _reject_unmatched_apprise_tags(fkey, fval, global_urls=urls)

    upsert_setting(db, "apprise_notifications_enabled", "true" if payload.enabled else "false")
    upsert_setting(db, "apprise_notifications_urls", urls)
    upsert_setting(db, "apprise_notifications_features", json.dumps(features))

    try:
        db.commit()
        log_user_action(
            "Updated Apprise notification settings",
            enabled=payload.enabled,
            url_count=len(parse_apprise_urls(urls)),
        )
        log_info(LogTags.API, "Apprise notification settings saved")
        return NotificationSettingsSaved(message="Apprise notification settings saved")
    except Exception as e:
        db.rollback()
        log_error(LogTags.API, f"Failed to save Apprise notification settings: {e}\n{traceback.format_exc()}")
        raise HTTPException(status_code=500, detail="Failed to save Apprise notification settings")


@router.post("/notifications/apprise/test")
def test_apprise_notification(
    payload: AppriseNotificationConfigRequest,
    db: Session = Depends(get_db),
) -> NotificationTestSent:
    """Send a test through every global Apprise URL and report each service's outcome."""
    urls_text = _resolve_apprise_urls(db, payload.urls)
    urls = parse_apprise_urls(urls_text)
    if not urls:
        raise HTTPException(status_code=400, detail="Add at least one Apprise URL to test")
    _reject_bad_apprise_urls(urls_text, label="Apprise URLs")

    enabled_features = [name for name, cfg in _normalize_apprise_features(payload.features).items() if cfg.get("enabled")]
    body = "\n".join([
        "Your Apprise URLs are configured correctly.",
        f"Notifications enabled: {'Yes' if payload.enabled else 'No'}",
        f"Enabled features: {', '.join(enabled_features) if enabled_features else 'None selected'}",
    ])

    try:
        outcome = send_apprise_test_notification(urls, title="PosterFlow Apprise Notifications Test", body=body)
    except Exception as e:
        log_error(LogTags.API, f"Apprise test notification failed: {e}")
        raise HTTPException(status_code=502, detail="Failed to send Apprise test notification")

    results = outcome.get("results") or []
    warnings = outcome.get("warnings") or []
    failed = [r for r in results if not r.get("ok")]
    for warning in warnings:
        log_warning(LogTags.API, f"Apprise test: {warning}")
    for r in failed:
        log_warning(LogTags.API, f"Apprise test delivery to {r.get('name')} failed", url=r.get("url"))

    failed_names = ", ".join(str(r.get("name")) for r in failed)
    reason = f" {warnings[0]}" if warnings else ""
    if results and len(failed) == len(results):
        raise HTTPException(status_code=400, detail=f"Apprise test failed for {failed_names}.{reason}")
    sent = len(results) - len(failed)
    if failed:
        return NotificationTestSent(success=True, message=f"Apprise test sent to {sent} of {len(results)} services. Failed: {failed_names}.{reason}")
    return NotificationTestSent(success=True, message=f"Apprise test notification sent to {sent} service{'s' if sent != 1 else ''}")


@router.get("/")
def get_settings(db: Session = Depends(get_db)) -> Dict[str, str]:
    """Get all settings (sensitive values are masked; job output, caches and the overlay settings are left out)"""
    settings = db.query(Setting).filter(Setting.key.notin_(INTERNAL_SETTING_KEYS)).all()
    payload: Dict[str, str] = {}
    for setting in settings:
        payload[setting.key] = setting.value
    # computed, not stored: the zone schedules actually run in
    payload["effective_timezone"] = str(get_app_timezone())
    return _mask_settings_payload(payload)


@router.get("/timezones")
def get_timezones() -> List[str]:
    return timezone_names()


@router.post("/reveal")
def reveal_sensitive_setting(
    payload: RevealSensitiveSettingRequest,
    db: Session = Depends(get_db),
) -> SensitiveSettingRevealed:
    """Reveal a specific sensitive value on explicit user request."""
    setting_key = payload.setting_key.strip()
    if not setting_key:
        raise HTTPException(status_code=400, detail="setting_key is required")

    if setting_key in NON_REVEALABLE_KEYS:
        raise HTTPException(status_code=403, detail="This setting cannot be revealed")

    if setting_key in SENSITIVE_PLAIN_KEYS:
        setting = get_setting(db, setting_key)
        return SensitiveSettingRevealed(
            setting_key=setting_key,
            field=None,
            instance_name=None,
            value=setting.value if setting and setting.value is not None else "",
        )

    if setting_key in SENSITIVE_JSON_KEYS:
        allowed_fields = SENSITIVE_JSON_KEYS[setting_key]
        field = (payload.field or "").strip() or allowed_fields[0]
        if field not in allowed_fields:
            raise HTTPException(status_code=400, detail="Requested field is not revealable for this setting")

        setting = get_setting(db, setting_key)
        if not setting or not setting.value:
            return SensitiveSettingRevealed(setting_key=setting_key, field=field, instance_name=None, value="")

        try:
            parsed = json.loads(setting.value)
        except json.JSONDecodeError:
            raise HTTPException(status_code=500, detail="Stored setting JSON is invalid")

        if isinstance(parsed, dict):
            # dict-of-dicts: instance_name is used as the sub-key (e.g. feature key)
            if payload.instance_name:
                sub_dict = parsed.get(payload.instance_name.strip())
                if not isinstance(sub_dict, dict):
                    raise HTTPException(status_code=404, detail="Requested item was not found")
                return SensitiveSettingRevealed(
                    setting_key=setting_key,
                    field=field,
                    instance_name=payload.instance_name.strip(),
                    value=str(sub_dict.get(field) or ""),
                )
            return SensitiveSettingRevealed(setting_key=setting_key, field=field, instance_name=None, value=str(parsed.get(field) or ""))

        if isinstance(parsed, list):
            target_item: Dict[str, Any] | None = None

            if isinstance(payload.index, int) and 0 <= payload.index < len(parsed):
                candidate = parsed[payload.index]
                if isinstance(candidate, dict):
                    target_item = candidate

            if target_item is None and payload.instance_name:
                normalized_name = payload.instance_name.strip()
                for item in parsed:
                    if not isinstance(item, dict):
                        continue
                    if str(item.get("name") or "").strip() == normalized_name:
                        target_item = item
                        break

            if target_item is None:
                raise HTTPException(status_code=404, detail="Requested instance was not found")

            return SensitiveSettingRevealed(setting_key=setting_key, field=field, instance_name=None, value=str(target_item.get(field) or ""))

        raise HTTPException(status_code=400, detail="Unsupported setting format")

    raise HTTPException(status_code=400, detail="Setting is not marked as sensitive/revealable")

@router.post("/bulk")
def save_bulk_settings(settings: Dict[str, str], db: Session = Depends(get_db)) -> SettingsSaved:
    """Save multiple settings at once.

    Only keys in BULK_SETTINGS_ALLOWLIST are accepted; unknown keys are dropped
    with a warning. Masked-placeholder values are silently preserved.
    """
    allowed: Dict[str, str] = {}
    rejected: List[str] = []

    for key, value in settings.items():
        if key in BULK_SETTINGS_ALLOWLIST:
            allowed[key] = value
        else:
            rejected.append(key)

    if rejected:
        log_warning(
            LogTags.API,
            f"Bulk settings: rejected {len(rejected)} disallowed key(s): {', '.join(sorted(rejected))}",
        )

    if not allowed:
        return SettingsSaved(message="Settings saved", count=0)

    if "timezone" in allowed:
        allowed["timezone"] = (allowed["timezone"] or "").strip()
        if allowed["timezone"] and parse_timezone(allowed["timezone"]) is None:
            raise HTTPException(status_code=400, detail=f"Unknown timezone: {allowed['timezone']}")

    # a masked or blank value is not a newly pasted token
    google_token = (allowed.get("google_token") or "").strip()
    if google_token and google_token != MASKED_VALUE:
        token_problem = google_token_problem(google_token)
        if token_problem:
            raise HTTPException(status_code=400, detail=token_problem)

    log_user_action(f"Saving settings: {', '.join(sorted(allowed.keys()))}")

    schedules_changed = False
    for key, value in allowed.items():
        resolved = _unmask_setting_value(key, value, db)
        if key == "plex_instances":
            # Must run before the upsert below so the old names are still readable.
            _sync_plex_name_keyed_settings(db, resolved)
        elif key in ("radarr_instances", "sonarr_instances"):
            schedules_changed = _sync_arr_name_keyed_settings(db, key, resolved) or schedules_changed
        upsert_setting(db, key, resolved)

    try:
        db.commit()
        log_info(LogTags.API, f"Successfully saved {len(allowed)} settings", count=len(allowed))
    except Exception as e:
        db.rollback()
        log_error(LogTags.API, f"Database error saving bulk settings: {e}\n{traceback.format_exc()}", count=len(allowed))
        raise HTTPException(status_code=500, detail="Failed to save settings")

    if "timezone" in allowed:
        set_app_timezone(allowed["timezone"])
        log_info(LogTags.SCHEDULER, f"Schedule times are now in {get_app_timezone()}")
    if "timezone" in allowed or schedules_changed:
        try:
            update_schedules()
        except Exception:
            # the settings are saved and in force, so a failed rebuild is not a failed save
            log_warning(LogTags.SCHEDULER, "Settings saved, but schedules were not rebuilt. They pick the change up on the next schedule change or restart.")

    return SettingsSaved(message="Settings saved", count=len(allowed))


@router.post("/service-account/upload")
async def upload_service_account_json(
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
) -> Dict[str, str]:
    """Upload and persist a Google service account JSON file path."""
    if not file.filename:
        raise HTTPException(status_code=400, detail="Missing file name")

    if not file.filename.lower().endswith(".json"):
        raise HTTPException(status_code=400, detail="Service account file must be a .json file")

    if file.size is not None and file.size > 50 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="Service account file must not exceed 50 MB")

    try:
        raw_content = await file.read()
        try:
            parsed = json.loads(raw_content.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise HTTPException(status_code=400, detail="Invalid JSON file")

        if not isinstance(parsed, dict):
            raise HTTPException(status_code=400, detail="Service account file must contain a JSON object")

        service_account_dir = app_settings.config_dir / "service_accounts"
        service_account_dir.mkdir(parents=True, exist_ok=True)

        safe_stem = Path(file.filename).stem.replace(" ", "_")
        saved_name = f"{safe_stem}_{uuid4().hex[:8]}.json"
        saved_path = service_account_dir / saved_name
        saved_path.write_bytes(raw_content)

        upsert_setting(db, "google_service_account_file", str(saved_path))
        db.commit()

        log_user_action(
            f"Uploaded Google service account JSON: {file.filename}",
            saved_path=str(saved_path),
        )
        log_success_message = "Service account JSON uploaded"
        log_info(LogTags.API, log_success_message, saved_path=str(saved_path))

        return {
            "message": "Service account JSON uploaded successfully",
            "path": str(saved_path),
        }
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        log_error(LogTags.API, f"Failed to upload service account JSON: {e}\n{traceback.format_exc()}")
        raise HTTPException(status_code=500, detail="Failed to upload service account JSON")

@router.get("/plex-libraries")
def get_plex_library_config(db: Session = Depends(get_db)) -> SavedLibraryConfigs:
    """Get Plex library configurations for all instances"""
    # Get stored library configurations
    config = get_setting(db, "plex_library_config")
    
    if not config or not config.value:
        log_warning(LogTags.API, "No media server library configurations found")
        return SavedLibraryConfigs(configs=[])
    
    try:
        configs = media_libraries_only(json.loads(config.value))
    except json.JSONDecodeError as e:
        log_error(LogTags.API, f"Invalid JSON in plex_library_config: {e}\n{traceback.format_exc()}")
        return SavedLibraryConfigs(configs=[])
    except Exception as e:
        log_error(LogTags.API, f"Error parsing plex_library_config: {e}\n{traceback.format_exc()}")
        return SavedLibraryConfigs(configs=[])
    return SavedLibraryConfigs(configs=configs)

@router.post("/plex-libraries")
def save_plex_library_config(config: SaveLibraryConfigRequest, db: Session = Depends(get_db)) -> LibraryConfigSaved:
    """Save library configuration for a Plex instance"""
    log_user_action(f"Saving library config for instance: {config.instance_name}")
    
    # Get existing configs
    existing_setting = get_setting(db, "plex_library_config")
    
    if existing_setting and existing_setting.value:
        try:
            configs = json.loads(existing_setting.value)
        except json.JSONDecodeError as e:
            log_error(LogTags.API, f"Invalid JSON in existing plex_library_config, resetting: {e}\n{traceback.format_exc()}")
            configs = []
        except Exception as e:
            log_error(LogTags.API, f"Error parsing existing plex_library_config, resetting: {e}\n{traceback.format_exc()}")
            configs = []
    else:
        configs = []
    
    # Find and update or append
    found = False
    for i, cfg in enumerate(configs):
        if cfg.get("instance_name") == config.instance_name:
            log_warning(LogTags.API, f"Overwriting existing library config for instance: {config.instance_name}", instance=config.instance_name)
            configs[i] = config.model_dump()
            found = True
            break
    
    if not found:
        configs.append(config.model_dump())
        _select_new_server_libraries(db, config.instance_name, config.libraries)
    
    # Save back
    config_json = json.dumps(configs)
    upsert_setting(db, "plex_library_config", config_json)
    
    try:
        db.commit()
        log_info(LogTags.API, f"Successfully saved library config for instance: {config.instance_name}", instance=config.instance_name, library_count=len(config.libraries))
    except Exception as e:
        db.rollback()
        log_error(LogTags.API, f"Database error saving library config: {e}\n{traceback.format_exc()}", instance=config.instance_name)
        raise HTTPException(status_code=500, detail="Failed to save library configuration")
    
    return LibraryConfigSaved(message="Library configuration saved", instance=config.instance_name)


# ---------------------------------------------------------------------------
# Asset Upload: Radarr/Sonarr instance -> Plex library routing map
# ---------------------------------------------------------------------------

ASSET_UPLOAD_INSTANCE_MAP_KEY = "asset_upload_instance_library_map"


class AssetUploadInstanceMapEntry(BaseModel):
    plex_instance: str
    library_key: str


class AssetUploadInstanceRouting(BaseModel):
    # The whole map: { "<arr instance name>": [ {plex_instance, library_key}, ... ] }. A save replaces it
    map: Dict[str, List[AssetUploadInstanceMapEntry]]


class AssetUploadInstanceRoutingSaved(BaseModel):
    message: str
    map: Dict[str, List[AssetUploadInstanceMapEntry]]


@router.get("/asset-upload-instance-map")
def get_asset_upload_instance_map(db: Session = Depends(get_db)) -> AssetUploadInstanceRouting:
    """Return the Radarr/Sonarr instance -> Plex library routing map for Asset Upload."""
    setting = get_setting(db, ASSET_UPLOAD_INSTANCE_MAP_KEY)
    if not setting or not setting.value:
        return AssetUploadInstanceRouting(map={})
    try:
        parsed = json.loads(setting.value)
    except json.JSONDecodeError as e:
        log_error(LogTags.API, f"Invalid JSON in {ASSET_UPLOAD_INSTANCE_MAP_KEY}: {e}\n{traceback.format_exc()}")
        return AssetUploadInstanceRouting(map={})
    return AssetUploadInstanceRouting(map=parsed if isinstance(parsed, dict) else {})


@router.post("/asset-upload-instance-map")
def save_asset_upload_instance_map(
    payload: AssetUploadInstanceRouting, db: Session = Depends(get_db)
) -> AssetUploadInstanceRoutingSaved:
    """Replace the Asset Upload instance -> library routing map.

    Instances absent from the map fall back to uploading to all enabled libraries.
    Empty library lists are dropped so an instance with no targets stays unmapped.
    """
    cleaned: Dict[str, List[Dict[str, str]]] = {}
    for instance_name, entries in payload.map.items():
        name = instance_name.strip()
        if not name:
            continue
        rows = [
            {"plex_instance": e.plex_instance.strip(), "library_key": e.library_key.strip()}
            for e in entries
            if e.plex_instance.strip() and e.library_key.strip()
        ]
        if rows:
            cleaned[name] = rows

    upsert_setting(db, ASSET_UPLOAD_INSTANCE_MAP_KEY, json.dumps(cleaned))
    try:
        db.commit()
        log_info(LogTags.API, "Saved Asset Upload instance->library map", instances=len(cleaned))
    except Exception as e:
        db.rollback()
        log_error(LogTags.API, f"Database error saving {ASSET_UPLOAD_INSTANCE_MAP_KEY}: {e}\n{traceback.format_exc()}")
        raise HTTPException(status_code=500, detail="Failed to save instance routing map")
    return AssetUploadInstanceRoutingSaved(message="Instance routing map saved", map=cleaned)


# ---------------------------------------------------------------------------
# GDrive storage path
# ---------------------------------------------------------------------------

class GdriveStoragePathRequest(BaseModel):
    path: str


class DriveStorageFolder(BaseModel):
    path: str  # "" = the default folder
    default_path: str
    is_docker: bool


class DriveStorageFolderSaved(BaseModel):
    path: str  # the folder now in use


@router.get("/gdrive-storage")
def get_gdrive_storage_path(db: Session = Depends(get_db)) -> DriveStorageFolder:
    """Return the current GDrive poster storage path setting."""
    setting = get_setting(db, "gdrive_storage_path")
    current_path = setting.value.strip() if setting and setting.value else ""
    return DriveStorageFolder(
        path=current_path,
        default_path=str(app_settings.config_dir / "posters" / "gdrive"),
        is_docker=running_in_container(),
    )


@router.post("/gdrive-storage")
def save_gdrive_storage_path(
    payload: GdriveStoragePathRequest,
    db: Session = Depends(get_db),
) -> DriveStorageFolderSaved:
    """Persist the GDrive poster storage path and apply it immediately."""
    from pathlib import Path as _Path
    from core.config import settings as app_settings

    raw = payload.path.strip()

    if raw:
        # Validate: must be an absolute path, no traversal
        try:
            _Path(raw).resolve()
        except Exception:
            raise HTTPException(status_code=400, detail="Invalid path")
        if ".." in _Path(raw).parts:
            raise HTTPException(status_code=400, detail="Path traversal not allowed")
        if not _Path(raw).is_absolute():
            raise HTTPException(status_code=400, detail="Path must be absolute")
        save_value = raw
        new_dir = _Path(raw)
    else:
        # Empty = revert to the configured default (env-aware, not container-only)
        save_value = ""
        new_dir = Settings().gdrive_dir

    upsert_setting(db, "gdrive_storage_path", save_value)
    try:
        db.commit()
    except Exception as e:
        db.rollback()
        log_error(LogTags.API, f"Failed to save gdrive_storage_path: {e}")
        raise HTTPException(status_code=500, detail="Failed to save setting")

    # Apply immediately (without restart)
    app_settings.gdrive_dir = new_dir
    new_dir.mkdir(parents=True, exist_ok=True)

    log_user_action("Updated GDrive storage path", path=str(new_dir))
    return DriveStorageFolderSaved(path=str(new_dir))


@router.get("/artwork-gdrive-storage")
def get_artwork_gdrive_storage_path(db: Session = Depends(get_db)) -> DriveStorageFolder:
    """Return the current GDrive artwork (logo/backdrop/squareart) storage path setting."""
    setting = get_setting(db, "artwork_gdrive_storage_path")
    current_path = setting.value.strip() if setting and setting.value else ""
    return DriveStorageFolder(
        path=current_path,
        default_path=str(app_settings.config_dir / "artwork" / "gdrive"),
        is_docker=running_in_container(),
    )


@router.post("/artwork-gdrive-storage")
def save_artwork_gdrive_storage_path(
    payload: GdriveStoragePathRequest,
    db: Session = Depends(get_db),
) -> DriveStorageFolderSaved:
    """Persist the GDrive artwork storage path and apply it immediately."""
    from pathlib import Path as _Path
    from core.config import settings as app_settings

    raw = payload.path.strip()

    if raw:
        try:
            _Path(raw).resolve()
        except Exception:
            raise HTTPException(status_code=400, detail="Invalid path")
        if ".." in _Path(raw).parts:
            raise HTTPException(status_code=400, detail="Path traversal not allowed")
        if not _Path(raw).is_absolute():
            raise HTTPException(status_code=400, detail="Path must be absolute")
        save_value = raw
        new_dir = _Path(raw)
    else:
        save_value = ""
        new_dir = Settings().artwork_gdrive_dir

    upsert_setting(db, "artwork_gdrive_storage_path", save_value)
    try:
        db.commit()
    except Exception as e:
        db.rollback()
        log_error(LogTags.API, f"Failed to save artwork_gdrive_storage_path: {e}")
        raise HTTPException(status_code=500, detail="Failed to save setting")

    # Apply immediately (without restart)
    app_settings.artwork_gdrive_dir = new_dir
    new_dir.mkdir(parents=True, exist_ok=True)

    log_user_action("Updated GDrive artwork storage path", path=str(new_dir))
    return DriveStorageFolderSaved(path=str(new_dir))


# ---------------------------------------------------------------------------
# Backup storage (scheduled backups destination + retention)
# ---------------------------------------------------------------------------

class BackupStorageRequest(BaseModel):
    path: str
    retention: int


class BackupStorage(BaseModel):
    path: str  # "" = the default folder
    retention: int
    default_path: str
    is_docker: bool


class BackupStorageSaved(BaseModel):
    path: str
    retention: int
    default_path: str


@router.get("/backup-storage")
def get_backup_storage(db: Session = Depends(get_db)) -> BackupStorage:
    """Return the scheduled-backup location ('' = default) and retention count."""
    from services.backup import default_backup_dir, get_backup_retention

    setting = get_setting(db, "backup_location")
    current_path = setting.value.strip() if setting and setting.value else ""
    return BackupStorage(
        path=current_path,
        retention=get_backup_retention(db),
        default_path=str(default_backup_dir()),
        is_docker=running_in_container(),
    )


@router.post("/backup-storage")
def save_backup_storage(
    payload: BackupStorageRequest,
    db: Session = Depends(get_db),
) -> BackupStorageSaved:
    """Persist the scheduled-backup location and retention count."""
    from pathlib import Path as _Path
    from services.backup import default_backup_dir

    raw = payload.path.strip()

    if raw:
        # Validate: must be an absolute path, no traversal
        try:
            _Path(raw).resolve()
        except Exception:
            raise HTTPException(status_code=400, detail="Invalid path")
        if ".." in _Path(raw).parts:
            raise HTTPException(status_code=400, detail="Path traversal not allowed")
        if not _Path(raw).is_absolute():
            raise HTTPException(status_code=400, detail="Path must be absolute")
        new_dir = _Path(raw)
    else:
        # Empty = use default
        new_dir = default_backup_dir()

    if payload.retention < 0 or payload.retention > 365:
        raise HTTPException(status_code=400, detail="Retention must be between 0 and 365")

    upsert_setting(db, "backup_location", raw)
    upsert_setting(db, "backup_retention", str(payload.retention))
    try:
        db.commit()
    except Exception as e:
        db.rollback()
        log_error(LogTags.API, f"Failed to save backup storage settings: {e}")
        raise HTTPException(status_code=500, detail="Failed to save setting")

    new_dir.mkdir(parents=True, exist_ok=True)

    log_user_action("Updated backup storage settings", path=str(new_dir), retention=payload.retention)
    return BackupStorageSaved(path=raw, retention=payload.retention, default_path=str(default_backup_dir()))
