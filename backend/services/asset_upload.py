import hashlib
import json
import os
import re
import tempfile
import threading
import time
import traceback
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, NamedTuple, Optional, Sequence, Set, Tuple

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from core.logging import LogTags, log_debug, log_error, log_info, log_warning
from models.artwork_drive import ITEM_ARTWORK_TYPES
from models.asset_upload import AssetUploadRecord
from models.server_poster import clear_server_posters, load_server_posters, server_poster_key, upsert_server_poster
from models.setting import get_setting, upsert_setting
from services.server_posters import poster_key, stable_poster_key, upload_sha
from util.image_types import IMAGE_EXTENSIONS
from util.poster_settings import get_poster_destination
from util.arr.client import create_arr_client
from util.constants import POSTER_ID_PATTERN
from util.data.normalization import normalize_titles
from util.media_server.client import MediaServerClient, create_media_server_client
from util.media_server.instances import TAGGED_IMAGE_SERVERS, instance_type, server_label, server_type_label
from util.media_server.plex import bundle_identity
from util.media_server.types import (
    CAP_EDITIONS,
    CAP_PER_LIBRARY_COLLECTIONS,
    CAP_SQUAREART,
    IMAGE_KIND_CARD,
    IMAGE_KIND_POSTER,
    IMAGE_KIND_SQUAREART,
    IDLESS_DETAIL_LIMIT,
    MediaServerItem,
    idless_item_label,
    provider_ids_conflict,
)
from util.posters.match import collection_title_variants
from util.posters.scanner import artwork_type_of, artwork_flat_base, card_flat_base, card_key, card_numbers, is_side_image
from util.fs_scan import iter_file_entries
from util.side_by_side import WORKERS, SideBySide
from util.id_providers import ID_PROVIDERS
from util.media_types import LIBRARY_TYPES, MEDIA_GROUPS, SHOW_PART_TYPES, TITLE_GROUPS


AssetUploadProgressCallback = Callable[[int, int, Dict[str, int], str], None]

# Why a file never reached a Plex item. Labels claim only what was determined —
# the index covers selected libraries only, so "absent from Plex" is never said.
UNMATCHED_REASONS = (
    "no_plex_match", "year_mismatch", "not_downloaded", "type_unresolved", "edition_pending", "collection_shadowed",
    "season_numbering_unverified", "other_items_folder",
)
UNMATCHED_REASON_LABELS = {
    "no_plex_match": "no server match",
    "year_mismatch": "year differs",
    "not_downloaded": "not downloaded",
    "type_unresolved": "type unresolved",
    "edition_pending": "edition pending",
    "collection_shadowed": "stale collection folder",
    "season_numbering_unverified": "season numbering unverified",
    "other_items_folder": "another item's folder",
}
# The same reasons spelled out, for the log where there is room to be unambiguous.
UNMATCHED_REASON_DETAIL = {
    "no_plex_match": "nothing in the selected media server libraries matched this title or its IDs "
                     "(absent from the server, titled differently there, or in a library you did not select)",
    "year_mismatch": "the title matched a library item but the server's year is different",
    "not_downloaded": "*arr knows the item but reports no downloaded file/episodes yet",
    "type_unresolved": "no IDs in the path and movie/show/collection could not be told apart",
    "edition_pending": "waiting for a specific movie edition to appear in Plex",
    "collection_shadowed": "a folder with no year or ID tokens (the collection convention) whose title also has a "
                           "year-tagged folder; the server has no collection by that name, so it was not applied to the movie/show",
    "season_numbering_unverified": "the show matched by folder name only (the server item carries no ids), so its season "
                                   "numbering can't be checked against the poster set; the show poster still applies",
    "other_items_folder": "the folder is a show's (season posters, cards or a {tvdb-} id) or is named like the movie or "
                          "show that shares its TMDB number, so it was not applied to this item",
}


def empty_unmatched_reasons() -> Dict[str, int]:
    return {reason: 0 for reason in UNMATCHED_REASONS}


def format_unmatched_reasons(reasons: Optional[Dict[str, Any]]) -> str:
    """'40 no Plex match, 15 not downloaded' — non-zero reasons only, empty string when clean."""
    if not isinstance(reasons, dict):
        return ""
    parts = [
        f"{int(reasons.get(reason, 0)):,} {UNMATCHED_REASON_LABELS[reason]}"
        for reason in UNMATCHED_REASONS
        if int(reasons.get(reason, 0) or 0) > 0
    ]
    return ", ".join(parts)


AWAITING_LISTED = 50  # files a run keeps for the waiting list


def waiting_lines(stats: Dict[str, Any], *, limit: int = 8) -> List[str]:
    """One line per show for the files whose season or episode the server does not have."""
    grouped: Dict[Tuple[str, str], List[str]] = {}
    for item in stats.get("awaiting_items") or []:
        grouped.setdefault((item["show"], item["where"]), []).append(item["part"])
    shown = sorted(grouped.items())[:limit]
    lines = [f"{show}: {', '.join(sorted(parts))} ({where})" for (show, where), parts in shown]
    rest = int(stats.get("awaiting_plex", 0)) - sum(len(parts) for _, parts in shown)
    if lines and rest > 0:
        lines.append(f"and {rest:,} more")
    return lines


def format_outcome_breakdown(
    kind: str,
    stats: Dict[str, Any],
    *,
    dry_run: bool,
    scanned_detail: str = "",
    final: bool = True,
) -> List[str]:
    """Per-file outcome block as lines, shared by posters and artwork. Lines rather
    than log calls so each caller emits through its own logger. `final` is off for a
    single-item pass: a webhook job may log several."""
    scanned = int(stats.get("scanned", 0))
    uploaded_files = int(stats.get("uploaded_files", 0))
    already_current = int(stats.get("already_current", 0))
    awaiting = int(stats.get("awaiting_plex", 0))
    errored = int(stats.get("errors", 0))
    unmatched = max(0, scanned - uploaded_files - already_current - awaiting - errored)
    reasons = stats.get("unmatched_reasons") if isinstance(stats.get("unmatched_reasons"), dict) else {}

    lines = [
        f"Outcome per {kind} file{' (final)' if final else ''}: {scanned:,} scanned{scanned_detail}",
        f"- {uploaded_files:,} {'would upload' if dry_run else 'uploaded'} — pushed to your media servers this run",
        f"- {already_current:,} already current — matched a server item that already has this exact file",
    ]
    if awaiting:
        waits_for = "a season" if kind == "poster" else "an episode"
        lines.append(
            f"- {awaiting:,} waiting for {waits_for} — the show matched, but the server does not have that {waits_for.split()[-1]}"
        )
        lines.extend(f"  - {line}" for line in waiting_lines(stats))
    if unmatched:
        lines.append(f"- {unmatched:,} unmatched — no server item to apply them to:")
        lines.extend(
            f"  - {int(count):,} {UNMATCHED_REASON_LABELS.get(reason, reason)}: "
            f"{UNMATCHED_REASON_DETAIL.get(reason, '')}"
            for reason, count in (reasons or {}).items()
            if int(count or 0)
        )
    if errored:
        lines.append(f"- {errored:,} errored — see the per-file errors above")
    return lines


def artwork_summary_lines(artwork_stats: Dict[str, Any], *, dry_run: bool, final: bool = True) -> List[str]:
    """Artwork's outcome block — the poster block plus the per-type split when anything uploaded."""
    lines = format_outcome_breakdown("artwork", artwork_stats, dry_run=dry_run, final=final)
    by_type = artwork_stats.get("by_type") if isinstance(artwork_stats.get("by_type"), dict) else {}
    if int(artwork_stats.get("uploaded_files", 0)):
        # Sub-bullet of the uploaded line, not whichever bucket lands last.
        lines.insert(
            2,
            f"  - {int(by_type.get('logo', 0))} logos, {int(by_type.get('background', 0))} backgrounds, "
            f"{int(by_type.get('squareart', 0))} squareart" + (f", {int(by_type['card'])} episode cards" if int(by_type.get("card", 0) or 0) else ""),
        )
    return lines


class AssetOutcome(NamedTuple):
    """Result of one asset's match+upload attempt."""
    uploaded: int
    matched: bool
    plex_targets: int  # distinct Plex items matched (2+ = same title in several libraries)
    media_counts: Dict[str, int]
    seasons_missing: int = 0
    skip_reason: Optional[str] = None
    waiting: Optional[Dict[str, str]] = None  # show, part and where, when the server lacks the season or episode


_UNSET = object()


class AssetUploadService:
    """Upload organized poster assets to Plex libraries."""

    # Plex 500s decoding very large images server-side. Downscale outliers past this longest
    # side, or over the byte cap (Kometa skips uploads at ~10MB — we downscale instead).
    MAX_UPLOAD_DIMENSION = 4000
    MAX_UPLOAD_BYTES = 10_000_000
    SETTING_RADARR_INSTANCES = "radarr_instances"
    SETTING_SONARR_INSTANCES = "sonarr_instances"
    SETTING_INSTANCE_LIBRARY_MAP = "asset_upload_instance_library_map"
    DEFAULT_EDITION_MOVIE = "default_edition"
    # Artwork subtypes the upload path handles (uploads route through MediaServerClient.upload_image).
    ARTWORK_KINDS = ITEM_ARTWORK_TYPES
    SETTING_UPLOAD_ARTWORK = "asset_upload_artwork"
    SETTING_UPLOAD_CARDS = "asset_upload_cards"
    ERROR_NO_PLEX_INSTANCES = "No media server instances configured. Configure in Settings → Media tab."
    ERROR_NO_LIBRARIES_SELECTED = "No media server libraries selected. Configure in Settings → Media tab."
    ERROR_INVALID_LIBRARY_CONFIG = "Invalid media server library configuration. Configure in Settings → Media tab."
    ERROR_INDEX_BUILD_FAILED = "Unable to build media server index from configured instances/libraries."
    MESSAGE_NO_POSTER_ASSETS = "No poster assets found to upload."
    # A server that does not answer is asked this many times, this far apart, before a run goes on without it
    SERVER_ASK_ATTEMPTS = 3
    SERVER_ASK_WAIT_SECONDS = 30
    REASON_COLLECTION_SHADOWED = "collection_shadowed"
    REASON_OTHER_ITEMS_FOLDER = "other_items_folder"
    # Assets of a full run handled at once. Their upload logic takes turns; what overlaps is
    # the wait on the media server and the drawing of a badge.
    UPLOAD_WORKERS = WORKERS

    def __init__(self, db: Session, upload_delay_ms: int = 50) -> None:
        self.db = db
        self.upload_delay_ms = max(0, upload_delay_ms)
        self._side = SideBySide()  # a full run's workers: the one holding its turn runs upload logic
        self._in_flight: Set[Tuple[str, Any, Any]] = set()  # titles with an upload under way
        self._pace_lock = threading.Lock()
        self._next_upload_at = 0.0
        self._record_cache: Dict[str, Optional[Dict[str, Any]]] = {}  # per-run in-memory cache of DB records
        self._overlay_hook: Any = _UNSET  # the overlay engine for this run, built on first poster upload
        self._run_clients: Dict[str, MediaServerClient] = {}  # per media server: the client a full run's index read it with
        self._by_instance: Dict[str, Dict[str, Any]] = {}  # per media server: posters/artwork uploaded or already current this run
        self._server_posters: Optional[Dict[str, Dict[str, Any]]] = None  # what we last put on each Jellyfin item, loaded on first use
        self._server_posters_pending = 0  # ledger rows and bundle notes flushed but not yet committed (committed in batches)
        self._season_libraries_loaded: Set[str] = set()  # libraries whose seasons were listed in one request
        self._lock_groups: Dict[str, List[MediaServerItem]] = {}  # "server:library:kind" → indexed Plex items, for batched lock fetches
        self._lock_group_of: Dict[str, str] = {}  # "server:item id" → that group key
        self._lock_groups_fetched: Set[str] = set()
        self._year_discrepancies: List[Dict[str, Any]] = []  # ID-matched uploads where folder year != Plex year
        self._local_assets_cache: Dict[str, List[Dict[str, Any]]] = {}
        self._local_artwork_cache: Dict[str, List[Dict[str, Any]]] = {}
        self._local_cards_cache: Dict[str, List[Dict[str, Any]]] = {}  # episode cards, found by the poster walk
        # Season lists per show, so N season posters don't refetch the same show N times.
        # Cleared at each run entry — webhook retries wait on the server scanning a season.
        self._season_list_cache: Dict[str, List[MediaServerItem]] = {}
        self._episode_list_cache: Dict[str, Dict[Tuple[int, int], MediaServerItem]] = {}  # a show's episodes by number, for its cards
        self._arr_availability_cache: Dict[str, Dict[str, Any]] = {}
        self._arr_availability_incomplete: bool = False
        self._arr_instance_scope: Optional[str] = None
        self.quiet_scan_logging = False  # webhooks: the placed-folder scan lines go to DEBUG
        self.quiet_targeted_logging = False  # webhooks: the looks of a wait leave the INFO lines to the search after it
        self._targeted_said: Dict[Tuple[str, ...], str] = {}  # last search line logged per subject, so a repeat is not logged again
        self._targeted_pending_instance_names: List[str] = []  # scoped servers the targeted index found nothing on
        self._targeted_found_in: List[str] = []  # "Plex 'name' / Movies" where the targeted index found the item
        self._unanswered_servers: Dict[str, str] = {}  # instance name → "Plex 'name'" of servers the last index build got no answer from
        self._server_asks: Dict[str, Tuple[int, float]] = {}  # instance name → (asks in a row that got no answer, when the last one ended)
        # Arr media folder basename (lowercased) -> instances it belongs to; filled by the availability build
        self._arr_folder_instances: Dict[str, Set[str]] = {}
        self._instance_allowance_cache: Dict[str, Optional[Dict[str, Set[str]]]] = {}
        self._instance_scope_warned: Set[str] = set()
        self._instance_scoped_paths: Set[str] = set()
        # Where routing let matched items upload and where it kept them off: servers, and "server / library" places
        self._routed_to_servers: Set[str] = set()
        self._routed_off_servers: Set[str] = set()
        self._routed_to_places: Set[str] = set()
        self._routed_off_places: Set[str] = set()
        self._expected_edition: Optional[str] = None
        self._expected_movie_file: Optional[str] = None
        # Server(s) still missing the expected edition this run; the webhook waits on them
        self._edition_pending_on: str = ""
        self._edition_wait_said: str = ""  # the servers the job has already said it waits on for the edition
        self._series_show_poster_status: Optional[str] = None
        self._single_target_reason: Optional[str] = None  # why is_single_target_fully_cached said no ("season_re_added")
        self._logged_missing_show_keys: set[str] = set()
        self._logged_missing_card_keys: set[str] = set()
        self._logged_missing_episode_keys: set[str] = set()
        self._logged_unverified_season_keys: set[str] = set()
        self._quiet_unmatched_logging: bool = False
        self._said_unmatched: Set[str] = set()  # single target: no-match lines already logged in this job
        self._said_artwork_summary: List[str] = []  # single target: the last artwork outcome block logged
        self._said_reupload: Set[str] = set()  # "reason|item|file" re-upload reasons already logged in this job
        self._said_other_folders: Set[str] = set()  # placed folders a job left to another Arr instance, already logged
        self._shrunk: Dict[str, Optional[str]] = {}  # files being handled → the shrunk copy their uploads share
        self._single_target = False  # one title (webhook, single upload): its lookups stay per item, never per library
        # Targeted (webhook) index: scoped servers that had no item yet, so the webhook keeps
        # retrying while the slower server (Jellyfin behind Plex, or the reverse) scans it in
        self._targeted_pending_servers: List[str] = []
        # The pending servers that hold the item but are still loading its details
        self._targeted_loading_servers: List[str] = []
        # Jellyfin items whose poster turned out not to be ours any more this run. Jellyfin brings a
        # removed item back under the same id with its own images, so its artwork goes up again too.
        self._server_lost_items: Set[str] = set()
        self._preflight_context_cache: Optional[
            Tuple[
                Optional[Dict[str, Any]],
                Optional[Path],
                Optional[Dict[str, Dict[str, List[Any]]]],
                Optional[Dict[str, Any]],
            ]
        ] = None

    def invalidate_preflight_cache(self) -> None:
        self._preflight_context_cache = None

    def invalidate_local_assets_cache(self) -> None:
        self._local_assets_cache = {}
        self._local_artwork_cache = {}
        self._local_cards_cache = {}

    def invalidate_arr_availability_cache(self) -> None:
        self._arr_availability_cache = {}

    def arr_availability_was_incomplete(self) -> bool:
        return self._arr_availability_incomplete

    def webhook_found_servers(self) -> List[str]:
        """Where the last targeted search found the item and routing lets it upload, as "Plex 'name' / Movies"."""
        kept_off = self._routed_off_places - self._routed_to_places
        return [place for place in self._targeted_found_in if place not in kept_off]

    def webhook_pending_instances(self) -> List[str]:
        """Instance names of the scoped servers that had no item at the last targeted search."""
        return list(self._targeted_pending_instance_names)

    def _instance_server_label(self, instance_name: str) -> str:
        """"Plex 'name'" / "Jellyfin 'name'" for a configured instance name."""
        for inst in self._get_plex_instances() or []:
            if inst.get("name") == instance_name:
                return server_label(instance_type(inst), instance_name)
        return instance_name

    def webhook_edition_pending(self) -> str:
        """Servers whose edition-aware item for the expected edition has not been scanned in yet."""
        return self._edition_pending_on

    def webhook_pending_servers(self) -> List[str]:
        """Media servers the last targeted index could not use yet: scoped ones with no item (still
        scanning it, or never getting it) and ones still loading the item's details."""
        return list(self._targeted_pending_servers)

    def webhook_loading_servers(self) -> List[str]:
        """The pending servers that have the item but are still loading its details."""
        return list(self._targeted_loading_servers)

    def unanswered_servers(self) -> List[str]:
        """Servers the last index build got no answer from, as "Plex 'name'"."""
        return list(self._unanswered_servers.values())

    def set_arr_instance_scope(self, arr_instance: Optional[str]) -> None:
        """Limit the ARR availability lookup to a single firing instance (webhook path).

        When set, ``_build_arr_availability_index`` only connects to the matching
        instance instead of every configured Radarr/Sonarr instance of that media
        type. Clears any cached availability so the scope takes effect immediately.
        """
        new_scope = arr_instance.strip() if isinstance(arr_instance, str) and arr_instance.strip() else None
        if new_scope != self._arr_instance_scope:
            self._arr_availability_cache = {}
        self._arr_instance_scope = new_scope

    def set_expected_edition(self, edition: Optional[str]) -> None:
        """Constrain movie matching to a specific edition for an edition-change upgrade.

        Pass the new edition title (or DEFAULT_EDITION_MOVIE for an edition removal).
        Until Plex has rescanned and an item with this edition exists, matching reports
        no match, so the webhook retry loop waits instead of uploading to the old item.
        """
        self._expected_edition = edition.strip() if isinstance(edition, str) and edition.strip() else None

    def set_expected_movie_file(self, path: Optional[str]) -> None:
        """Name of the movie file an arr just imported (webhook path).

        Jellyfin derives a movie's item id from its file path, so after an upgrade renames
        the file, the item a search still finds is the one Jellyfin deletes on its next
        scan. Targeted searches drop Jellyfin movies pointing at any other file, so the
        webhook waits for the rescanned item instead of uploading to the doomed one.
        """
        self._expected_movie_file = self._file_name(path) or None

    @staticmethod
    def _file_name(path: Any) -> str:
        """Final path component, whichever separator the source uses."""
        return re.split(r"[\\/]", str(path or "").strip())[-1].strip()

    def _split_stale_jellyfin_movies(self, items: List[Any]) -> Tuple[List[Any], List[Any]]:
        """(items on the expected file or with no path, items still pointing at another file)."""
        expected = (self._expected_movie_file or "").lower()
        fresh: List[Any] = []
        stale: List[Any] = []
        for item in items:
            names = {self._file_name(p).lower() for p in (getattr(item, "paths", None) or []) if p}
            (stale if names and expected not in names else fresh).append(item)
        return fresh, stale

    @staticmethod
    def _normalize_edition(edition: Optional[str]) -> str:
        return str(edition or "").strip().lower()

    def invalidate_record_cache(self) -> None:
        self._record_cache = {}
        self.commit_server_posters()

    def commit_server_posters(self) -> None:
        """Commit ledger rows and bundle notes written since the last batch (the jobs call this when they finish)."""
        if self._server_posters_pending:
            try:
                self.db.commit()
            except SQLAlchemyError as e:
                self.db.rollback()
                log_debug(LogTags.UPLOADER, f"Could not commit the server poster ledger: {e}")
            self._server_posters_pending = 0

    def _log_unmatched(self, message: str, **context: Any) -> None:
        if self._quiet_unmatched_logging:
            # A webhook job's retries find the same thing until a server catches up; say it once
            if message in self._said_unmatched:
                return
            self._said_unmatched.add(message)
            log_debug(LogTags.UPLOADER, message, **context)
        else:
            log_info(LogTags.UPLOADER, message, **context)

    def _begin_upload_run(self, *, single_target: bool) -> None:
        self._year_discrepancies = []
        self._edition_pending_on = ""
        self._quiet_unmatched_logging = single_target
        # Single-target = a webhook job's many passes share one dedupe scope, so don't reset it.
        if not single_target:
            self._edition_wait_said = ""
            self._logged_missing_show_keys = set()
            self._logged_unverified_season_keys = set()
            self._logged_missing_card_keys = set()
            self._logged_missing_episode_keys = set()

    @staticmethod
    def _empty_media_upload_counts() -> Dict[str, int]:
        return {
            "movies": 0,
            "shows": 0,
            "seasons": 0,
            "collections": 0,
        }

    def _base_result_stats(self, scanned: int = 0) -> Dict[str, Any]:
        self._by_instance = {}  # a fresh per-server tally for this run; the stats carry the same dict
        return {
            "scanned": scanned,
            "matched": 0,
            "uploaded": 0,
            "would_upload": 0,
            "skipped": 0,
            "errors": 0,
            "plex_seasons_missing": 0,
            "plex_targets": 0,
            "multi_library_assets": 0,
            "unmatched_reasons": empty_unmatched_reasons(),
            # Outcome buckets; every scanned file lands in exactly one, summing to scanned.
            "uploaded_files": 0,
            "already_current": 0,
            "awaiting_plex": 0,
            "awaiting_items": [],
            "by_instance": self._by_instance,
        }

    def _no_assets_result(self, message: str) -> Dict[str, Any]:
        return {
            "success": True,
            "message": message,
            "stats": self._base_result_stats(),
        }

    @staticmethod
    def _error_result(error: str) -> Dict[str, Any]:
        return {
            "success": False,
            "error": error,
        }

    def _build_run_stats(
        self,
        local_assets: List[Dict[str, Any]],
        library_totals: Dict[str, Any],
    ) -> Dict[str, Any]:
        return {
            **self._base_result_stats(scanned=len(local_assets)),
            "main_assets": sum(1 for asset in local_assets if asset.get("asset_type") == "main"),
            "season_assets": sum(1 for asset in local_assets if asset.get("asset_type") == "season"),
            "library_totals": library_totals,
            "media_upload_counts": self._empty_media_upload_counts(),  # uploads: a file sent to two servers counts twice
            "media_file_counts": self._empty_media_upload_counts(),  # files, like uploaded_files
            "artwork": {
                "scanned": 0,
                "matched": 0,
                "uploaded": 0,
                "would_upload": 0,
                "skipped": 0,
                "errors": 0,
                "by_type": {"logo": 0, "background": 0, "squareart": 0, "card": 0},
                "unmatched_reasons": empty_unmatched_reasons(),
                "uploaded_files": 0,
                "already_current": 0,
                "awaiting_plex": 0,
                "awaiting_items": [],
            },
        }

    @staticmethod
    def _run_success_result(
        *,
        dry_run: bool,
        stats: Dict[str, Any],
        completed_message: str,
        dry_run_message: str,
    ) -> Dict[str, Any]:
        return {
            "success": True,
            "message": dry_run_message if dry_run else completed_message,
            "dry_run": dry_run,
            "stats": stats,
        }

    def _process_assets_for_upload(
        self,
        *,
        local_assets: List[Dict[str, Any]],
        index: Dict[str, Dict[str, List[Any]]],
        stats: Dict[str, Any],
        dry_run: bool,
        arr_availability: Dict[str, Any],
        remove_overlay_label: bool,
        media_type_filter: Optional[str] = None,
        progress_callback: Optional[AssetUploadProgressCallback] = None,
        at_once: bool = False,
    ) -> None:
        total_assets = len(local_assets)
        done = 0

        def handle(asset: Dict[str, Any]) -> None:
            nonlocal done
            progress_message = ""
            try:
                with self._one_shrunk_copy(str(asset.get("path") or "")):
                    outcome = self._upload_asset(
                        asset,
                        index,
                        dry_run,
                        media_type_filter=media_type_filter,
                        arr_availability=arr_availability,
                        remove_overlay_label=remove_overlay_label,
                    )
                uploaded_count = outcome.uploaded
                stats["plex_targets"] += outcome.plex_targets
                if outcome.plex_targets > 1:
                    stats["multi_library_assets"] += 1
                for key, value in outcome.media_counts.items():
                    stats["media_upload_counts"][key] += int(value)
                    if int(value):
                        stats["media_file_counts"][key] += 1
                if outcome.matched:
                    stats["matched"] += 1
                    if uploaded_count > 0:
                        stats["uploaded_files"] += 1
                    elif outcome.seasons_missing:
                        stats["awaiting_plex"] += 1
                        self._note_waiting(stats, outcome)
                    else:
                        stats["already_current"] += 1
                elif outcome.skip_reason in stats["unmatched_reasons"]:
                    stats["unmatched_reasons"][outcome.skip_reason] += 1
                if dry_run:
                    stats["would_upload"] += uploaded_count
                else:
                    stats["uploaded"] += uploaded_count
                if uploaded_count == 0:
                    stats["skipped"] += 1
                if outcome.seasons_missing:
                    stats["plex_seasons_missing"] = int(stats.get("plex_seasons_missing", 0)) + outcome.seasons_missing

                done += 1
                file_name = Path(str(asset.get("path") or "")).name
                upload_label = "would upload" if dry_run else "uploaded"
                upload_value = int(stats.get("would_upload" if dry_run else "uploaded", 0))
                progress_message = (
                    f"Processed {done}/{total_assets}: {file_name} | "
                    f"matched={int(stats.get('matched', 0))}, {upload_label}={upload_value}, "
                    f"skipped={int(stats.get('skipped', 0))}, errors={int(stats.get('errors', 0))}"
                )
            except Exception as e:
                # only a database error needs the session recovered before the next asset
                if isinstance(e, SQLAlchemyError):
                    self.db.rollback()
                stats["errors"] += 1
                done += 1
                log_error(LogTags.UPLOADER, f"Failed processing asset '{asset['path']}': {e}\n{traceback.format_exc()}")
                file_name = Path(str(asset.get("path") or "")).name
                progress_message = (
                    f"Processed {done}/{total_assets}: {file_name} | "
                    f"matched={int(stats.get('matched', 0))}, "
                    f"uploaded={int(stats.get('uploaded', 0))}, "
                    f"skipped={int(stats.get('skipped', 0))}, errors={int(stats.get('errors', 0))}"
                )

            if progress_callback:
                try:
                    progress_callback(
                        done,
                        total_assets,
                        {
                            "matched": int(stats.get("matched", 0)),
                            "uploaded": int(stats.get("uploaded", 0)),
                            "would_upload": int(stats.get("would_upload", 0)),
                            "skipped": int(stats.get("skipped", 0)),
                            "errors": int(stats.get("errors", 0)),
                        },
                        progress_message,
                    )
                except Exception as callback_error:
                    log_warning(LogTags.UPLOADER, f"Upload progress callback failed: {callback_error}")

        self._each_asset(local_assets, handle, at_once=at_once and not dry_run)

    def _each_asset(self, assets: List[Dict[str, Any]], handle: Callable[[Dict[str, Any]], None], *, at_once: bool,
                    together: Optional[Callable[[Dict[str, Any]], Any]] = None) -> None:
        """Run `handle` on every asset in order: one after another, or UPLOAD_WORKERS at a time.
        Side by side, a worker holds the turn while its upload logic runs and gives it up while
        it waits on the server, so records, counters and logs are only ever touched by one.
        Neighbors that `together` gives one key (a title's artwork files) stay with one worker,
        in order. A cancelled job starts no new asset; the ones under way finish and are recorded."""
        self._side.each(assets, handle, workers=self.UPLOAD_WORKERS if at_once else 1, together=together, name="upload")

    def _off_turn(self):
        """Let the other uploads of a full run carry on while this one waits on the server.
        Outside such a run nothing holds the turn and this does nothing."""
        return self._side.off_turn()

    def _claim(self, item: MediaServerItem, parent: Optional[MediaServerItem] = None) -> Optional[Tuple[str, Any, Any]]:
        """One upload at a time per title on the server, whatever the kind of image. Plex keeps
        only one of the selections when two images reach a title at the same moment, and a title
        in two libraries shares its bundle: tidying it must not meet the other copy's upload.
        Seasons are items of their own, so a show's seasons still go side by side."""
        if not self._side.on_turn:
            return None
        client = item.client
        where: Any = bundle_identity(item, parent) if getattr(client, "server_type", "") == "plex" else None
        key = (str(getattr(client, "instance_name", "") or ""), where or str(item.item_id), item.index if item.item_type == "season" else None)
        while key in self._in_flight:
            self._side.wait()
        self._in_flight.add(key)
        return key

    def _release(self, key: Optional[Tuple[str, Any, Any]]) -> None:
        if key is not None:
            self._in_flight.discard(key)
            self._side.notify()

    def _pause(self, seconds: float) -> None:
        """The pause between uploads. Side by side they share it: this worker goes on only when
        `seconds` have passed since the last one did, so the setting still caps the pace."""
        if seconds <= 0:
            return
        if not self._side.on_turn:
            time.sleep(seconds)
            return
        with self._off_turn():
            with self._pace_lock:
                now = time.monotonic()
                slot = max(now, self._next_upload_at)
                self._next_upload_at = slot + seconds
            time.sleep(max(0.0, slot + seconds - now))

    def _prepare_upload_context(
        self,
        *,
        force_refresh: bool = False,
    ) -> Tuple[
        Optional[Dict[str, Any]],
        Optional[Path],
        Optional[Dict[str, Dict[str, List[Any]]]],
        Optional[Dict[str, Any]],
    ]:
        if not force_refresh and self._preflight_context_cache is not None:
            return self._preflight_context_cache

        destination_dir = self._get_destination_dir()
        plex_instances = self._get_plex_instances()

        if not plex_instances:
            return self._error_result(self.ERROR_NO_PLEX_INSTANCES), None, None, None

        selected_libraries, selected_libraries_error = self._get_selected_libraries(plex_instances)
        if selected_libraries_error:
            return self._error_result(selected_libraries_error), None, None, None

        index, library_totals = self._build_plex_index(plex_instances, selected_libraries)
        if not index:
            log_warning(
                LogTags.UPLOADER,
                "Upload preflight failed: unable to build index from configured instances/libraries",
                preflight_connectivity_failed=True,
                matching_skipped=True,
            )
            return self._error_result(self.ERROR_INDEX_BUILD_FAILED), None, None, None
        if not library_totals:
            log_warning(
                LogTags.UPLOADER,
                "Upload preflight failed: no reachable media server libraries from configured instances",
                preflight_connectivity_failed=True,
                matching_skipped=True,
            )
            return self._error_result(self.ERROR_INDEX_BUILD_FAILED), None, None, None

        context = (None, destination_dir, index, library_totals)
        self._preflight_context_cache = context
        return context

    def _get_arr_availability_index(self, media_type_filter: Optional[str] = None, *, force_refresh: bool = False) -> Dict[str, Any]:
        cache_key = f"{self._arr_instance_scope or ''}|{str(media_type_filter or '').strip().lower()}"
        if not force_refresh and cache_key in self._arr_availability_cache:
            return self._arr_availability_cache[cache_key]

        availability = self._build_arr_availability_index(media_type_filter=media_type_filter)
        self._arr_availability_cache[cache_key] = availability
        return availability

    def _get_local_assets(self, destination: Path, *, force_refresh: bool = False) -> List[Dict[str, Any]]:
        cache_key = str(destination)
        if not force_refresh and cache_key in self._local_assets_cache:
            return self._local_assets_cache[cache_key]

        discovered_assets = self._discover_local_assets(destination)
        self._local_assets_cache[cache_key] = discovered_assets
        return discovered_assets

    def _get_local_artwork(self, destination: Path, *, force_refresh: bool = False) -> List[Dict[str, Any]]:
        cache_key = str(destination)
        if not force_refresh and cache_key in self._local_artwork_cache:
            return self._local_artwork_cache[cache_key]
        discovered = self._discover_local_artwork(destination)
        self._local_artwork_cache[cache_key] = discovered
        return discovered

    def _get_local_cards(self, destination: Path) -> List[Dict[str, Any]]:
        self._get_local_assets(destination)
        return self._local_cards_cache.get(str(destination), [])

    def _local_art(self, destination: Path, *, artwork: bool, cards: bool) -> List[Dict[str, Any]]:
        """What the artwork pass uploads: item artwork, episode cards, or both."""
        return (self._get_local_artwork(destination) if artwork else []) + (self._get_local_cards(destination) if cards else [])

    def _load_json_setting(
        self,
        setting_key: str,
        missing_default: Any,
        *,
        invalid_default: Any = None,
        invalid_json_log_level: Optional[str] = None,
    ) -> Any:
        if invalid_default is None:
            invalid_default = missing_default

        setting = get_setting(self.db, setting_key)
        if not setting or not setting.value:
            return missing_default

        try:
            return json.loads(setting.value)
        except json.JSONDecodeError:
            if invalid_json_log_level == "error":
                log_error(LogTags.UPLOADER, f"Invalid JSON in {setting_key} setting")
            elif invalid_json_log_level == "warning":
                log_warning(LogTags.UPLOADER, f"Invalid JSON in {setting_key}")
            return invalid_default

    def run_full_upload(
        self,
        dry_run: bool = False,
        reapply: bool = False,
        remove_overlay_label: bool = False,
        progress_callback: Optional[AssetUploadProgressCallback] = None,
    ) -> Dict[str, Any]:
        self._single_target = False
        self._season_list_cache.clear()
        self._episode_list_cache.clear()
        if reapply and not dry_run:
            self._clear_upload_cache()
            log_info(LogTags.UPLOADER, "Reapply enabled: cleared upload cache before run")
        elif reapply and dry_run:
            log_info(LogTags.UPLOADER, "Reapply requested in dry run: skipped upload cache clear")

        preflight_error, destination_dir, index, library_totals = self._prepare_upload_context()
        if preflight_error:
            return preflight_error

        if destination_dir is None or index is None or library_totals is None:
            return self._error_result("Upload preflight returned incomplete context.")

        local_assets = self._get_local_assets(destination_dir)
        artwork_assets = self._local_art(destination_dir, artwork=self._is_artwork_upload_enabled(), cards=self._is_card_upload_enabled())
        if not local_assets and not artwork_assets:
            return self._no_assets_result(self.MESSAGE_NO_POSTER_ASSETS)

        stats = self._build_run_stats(local_assets, library_totals)
        self._begin_upload_run(single_target=False)
        if self.overlays is not None:
            self.overlays.preload_records()
        self._preload_overlay_media(progress_callback)
        arr_availability = self._get_arr_availability_index()
        # Each part counts its own items; the job's bar gets each part's share of the whole run.
        # The files take the first half when the badging of what has no file follows them.
        files_end = 0.5 if self.badges_the_rest() else 1.0
        posters_end = files_end * len(local_assets) / (len(local_assets) + len(artwork_assets))
        if local_assets:
            self._process_assets_for_upload(
                local_assets=local_assets,
                index=index,
                stats=stats,
                dry_run=dry_run,
                arr_availability=arr_availability,
                remove_overlay_label=remove_overlay_label,
                progress_callback=self._part_progress(progress_callback, 0.0, posters_end),
                at_once=True,
            )
        if artwork_assets:
            stats["artwork"]["scanned"] = len(artwork_assets)
            self._process_artwork_for_upload(
                artwork_assets=artwork_assets,
                index=index,
                stats=stats,
                dry_run=dry_run,
                arr_availability=arr_availability,
                progress_callback=self._part_progress(progress_callback, posters_end, files_end),
                at_once=True,
            )
            # Full runs log artwork from the job layer; run_single_upload has no summary.
        self._badge_the_rest(dry_run=dry_run, progress_callback=self._part_progress(progress_callback, files_end, 1.0))
        self._log_routing_summary()
        stats["year_discrepancies"] = list(self._year_discrepancies)
        stats["servers_skipped"] = self.unanswered_servers()

        self._persist_upload_cache()

        return self._run_success_result(
            dry_run=dry_run,
            stats=stats,
            completed_message="Asset upload completed",
            dry_run_message="Asset upload dry run completed",
        )

    def run_single_upload(
        self,
        *,
        media_type: str,
        title: str,
        year: Optional[int] = None,
        season_number: Optional[int] = None,
        tmdb_id: Optional[int] = None,
        tvdb_id: Optional[int] = None,
        imdb_id: Optional[str] = None,
        plex_rating_key: Optional[str] = None,
        dry_run: bool = False,
        reapply: bool = False,
        remove_overlay_label: bool = False,
        include_artwork: bool = False,
        include_cards: bool = False,
        only_episodes: Optional[Iterable[Tuple[int, int]]] = None,
        progress_callback: Optional[AssetUploadProgressCallback] = None,
    ) -> Dict[str, Any]:
        """only_episodes: send the cards of these (season, episode) pairs and nothing else of the title."""
        self._single_target = True
        self._season_list_cache.clear()
        self._episode_list_cache.clear()
        cards_only = None if only_episodes is None else {(int(season), int(number)) for season, number in only_episodes}
        if reapply and not dry_run:
            removed_entries = self.clear_upload_cache_for_target(
                media_type=media_type,
                title=title,
                year=year,
                season_number=season_number,
                tmdb_id=tmdb_id,
                tvdb_id=tvdb_id,
                imdb_id=imdb_id,
            )
            log_info(
                LogTags.UPLOADER,
                "Reapply enabled: cleared upload cache for single target before run",
                media_type=media_type,
                title=title,
                removed_entries=removed_entries,
            )
        elif reapply and dry_run:
            log_info(
                LogTags.UPLOADER,
                "Reapply requested in dry run: skipped upload cache clear for single target",
                media_type=media_type,
                title=title,
            )

        preflight_error, destination_dir, index, library_totals = self._prepare_upload_context()
        if preflight_error:
            return preflight_error

        if destination_dir is None or index is None or library_totals is None:
            return self._error_result("Upload preflight returned incomplete context.")

        all_assets = self._get_local_assets(destination_dir)
        artwork_all = self._local_art(destination_dir, artwork=include_artwork, cards=include_cards)
        if not all_assets and not artwork_all:
            return self._no_assets_result(self.MESSAGE_NO_POSTER_ASSETS)

        media_type_normalized = media_type.lower().strip()
        local_assets = self._select_local_assets_for_target(
            all_assets,
            media_type=media_type_normalized,
            title=title,
            year=year,
            season_number=season_number,
            tmdb_id=tmdb_id,
            tvdb_id=tvdb_id,
            imdb_id=imdb_id,
            index=index,
        ) if all_assets and cards_only is None else []

        # Artwork is per-title (no seasons), so match the item regardless of the
        # triggering season — a season webhook still refreshes the show's artwork.
        target_artwork = self._cards_of_season(self._select_local_assets_for_target(
            artwork_all,
            media_type=media_type_normalized,
            title=title,
            year=year,
            season_number=None,
            tmdb_id=tmdb_id,
            tvdb_id=tvdb_id,
            imdb_id=imdb_id,
            index=index,
        ), season_number) if artwork_all else []
        if cards_only is not None:
            target_artwork = [asset for asset in target_artwork if asset.get("asset_type") == "episode"
                              and (int(asset["season_number"]), int(asset["episode_number"])) in cards_only]

        if not local_assets and not target_artwork:
            return self._no_assets_result(f"No local assets found for '{title}'.")

        stats = self._build_run_stats(local_assets, library_totals)
        self._begin_upload_run(single_target=True)
        arr_availability = self._get_arr_availability_index(media_type_filter=media_type_normalized)
        if local_assets:
            self._process_assets_for_upload(
                local_assets=local_assets,
                index=index,
                stats=stats,
                dry_run=dry_run,
                arr_availability=arr_availability,
                remove_overlay_label=remove_overlay_label,
                media_type_filter=media_type_normalized,
                progress_callback=progress_callback,
            )
        if target_artwork:
            stats["artwork"]["scanned"] = len(target_artwork)
            self._process_artwork_for_upload(
                artwork_assets=target_artwork,
                index=index,
                stats=stats,
                dry_run=dry_run,
                arr_availability=arr_availability,
            )
            self._log_artwork_summary(stats, dry_run=dry_run)
        stats["year_discrepancies"] = list(self._year_discrepancies)
        stats["servers_skipped"] = self.unanswered_servers()

        self._persist_upload_cache()

        return self._run_success_result(
            dry_run=dry_run,
            stats=stats,
            completed_message="Single-item upload completed",
            dry_run_message="Single-item dry run completed",
        )

    def is_single_target_fully_cached(
        self,
        *,
        media_type: str,
        title: str,
        year: Optional[int] = None,
        season_number: Optional[int] = None,
        tmdb_id: Optional[int] = None,
        tvdb_id: Optional[int] = None,
        imdb_id: Optional[str] = None,
        include_artwork: bool = False,
        include_cards: bool = False,
    ) -> bool:
        """Return True when a target resolves to local assets that are already cached for all matched Plex targets.

        When include_artwork is set, the target's artwork (logo/background/squareart) must ALSO
        be cached — so a re-fired webhook whose poster is cached still runs to push new artwork.
        """
        self._single_target_reason = None
        self._single_target = True
        preflight_error, destination_dir, index, _library_totals = self._prepare_upload_context()
        if preflight_error:
            return False
        if destination_dir is None or index is None:
            return False

        all_assets = self._get_local_assets(destination_dir)
        if not all_assets:
            return False

        media_type_normalized = media_type.lower().strip()
        local_assets = self._select_local_assets_for_target(
            all_assets,
            media_type=media_type_normalized,
            title=title,
            year=year,
            season_number=season_number,
            tmdb_id=tmdb_id,
            tvdb_id=tvdb_id,
            imdb_id=imdb_id,
            index=index,
        )
        if not local_assets:
            return False

        arr_availability = self._get_arr_availability_index(media_type_filter=media_type_normalized)
        for asset in local_assets:
            if not self._is_asset_fully_cached_for_targets(
                asset,
                index=index,
                media_type_filter=media_type_normalized,
                arr_availability=arr_availability,
            ):
                return False

        if include_artwork or include_cards:
            # Artwork is per-title (season_number=None), so a season webhook still checks
            # the show's artwork. No artwork on disk → nothing to upload → still "cached".
            target_artwork = self._cards_of_season(self._select_local_assets_for_target(
                self._local_art(destination_dir, artwork=include_artwork, cards=include_cards),
                media_type=media_type_normalized,
                title=title,
                year=year,
                season_number=None,
                tmdb_id=tmdb_id,
                tvdb_id=tvdb_id,
                imdb_id=imdb_id,
                index=index,
            ), season_number)
            for asset in target_artwork:
                if not self._is_artwork_cached_for_targets(asset, index=index, arr_availability=arr_availability):
                    return False

        return True

    def is_series_show_poster_cached(
        self,
        *,
        title: str,
        year: Optional[int] = None,
        tmdb_id: Optional[int] = None,
        tvdb_id: Optional[int] = None,
        imdb_id: Optional[str] = None,
    ) -> bool:
        """True when the show poster is current. Read-only; also records why-not in _series_show_poster_status (current/re_added/not_uploaded/needs_apply) for webhook logging."""
        self._series_show_poster_status = "not_uploaded"
        self._single_target = True
        preflight_error, destination_dir, index, _library_totals = self._prepare_upload_context()
        if preflight_error or destination_dir is None or index is None:
            self._series_show_poster_status = "needs_apply"
            return False

        all_assets = self._get_local_assets(destination_dir)
        if not all_assets:
            return False

        local_assets = self._select_local_assets_for_target(
            all_assets,
            media_type="show",
            title=title,
            year=year,
            season_number=None,
            tmdb_id=tmdb_id,
            tvdb_id=tvdb_id,
            imdb_id=imdb_id,
            index=index,
        )
        if not local_assets:
            return False

        show_main_assets = [asset for asset in local_assets if str(asset.get("asset_type") or "") == "main"]
        if not show_main_assets:
            return False

        arr_availability = self._get_arr_availability_index(media_type_filter="show")
        saw_prior_upload = False
        saw_re_added = False
        for asset in show_main_assets:
            if self._is_asset_fully_cached_for_targets(
                asset,
                index=index,
                media_type_filter="show",
                arr_availability=arr_availability,
            ):
                self._series_show_poster_status = "current"
                return True

            record = self._get_uploaded_record(str(asset.get("path") or ""))
            uploaded_rating_keys = set(record.get("uploaded_to_rating_keys", []))
            if record.get("uploaded_to_libraries") or record.get("uploaded_to_library_keys") or uploaded_rating_keys:
                saw_prior_upload = True
                asset_id_keys = self._extract_asset_id_keys(asset)
                if not asset_id_keys and arr_availability:
                    asset_id_keys = self._arr_id_keys_for_asset(asset, arr_availability, inferred_filter="show")
                shows = self._dedupe_plex_items(
                    self._scope_candidates_to_asset(
                        asset,
                        self._resolve_index_candidates(
                            index["shows"],
                            str(asset.get("media_key") or ""),
                            asset_id_keys,
                            asset.get("folder_year"),
                        ),
                    )
                )
                if any(self._rating_key_indicates_change(self._item_rating_key(s), uploaded_rating_keys) for s in shows):
                    saw_re_added = True

        if saw_re_added:
            self._series_show_poster_status = "re_added"
        elif saw_prior_upload:
            self._series_show_poster_status = "needs_apply"
        else:
            self._series_show_poster_status = "not_uploaded"
        return False

    def _is_asset_fully_cached_for_targets(
        self,
        asset: Dict[str, Any],
        *,
        index: Dict[str, Dict[str, List[Any]]],
        media_type_filter: Optional[str],
        arr_availability: Optional[Dict[str, Any]],
    ) -> bool:
        file_path = str(asset.get("path") or "")
        uploaded_record = self._get_uploaded_record(file_path)
        uploaded_to_libraries = set(uploaded_record.get("uploaded_to_libraries", []))
        uploaded_to_library_keys = set(uploaded_record.get("uploaded_to_library_keys", []))
        uploaded_rating_keys = set(uploaded_record.get("uploaded_to_rating_keys", []))
        uploaded_editions = set(uploaded_record.get("uploaded_editions", []))
        uploaded_media_types = set(uploaded_record.get("uploaded_media_types", []))

        media_key = str(asset.get("media_key") or "")
        folder_year = asset.get("folder_year")
        folder_name = asset.get("folder_name")
        asset_id_keys = self._extract_asset_id_keys(asset)
        if not asset_id_keys and arr_availability:
            # As the upload does: a folder with no ids in its name takes the ids its Arr holds.
            asset_id_keys = self._arr_id_keys_for_asset(asset, arr_availability, inferred_filter=media_type_filter)
        movies_raw, shows_raw, collections_raw = self._scope_candidate_lists(
            asset,
            self._resolve_index_candidates(index["movies"], media_key, asset_id_keys, folder_year, folder_name),
            self._resolve_index_candidates(index["shows"], media_key, asset_id_keys, folder_year, folder_name),
            self._resolve_index_candidates(index["collections"], media_key, asset_id_keys, folder_year),
        )

        if str(asset.get("asset_type") or "").lower() == "season":
            shows = self._dedupe_plex_items(shows_raw)
            if not shows:
                return False

            season_value = asset.get("season_number")
            if season_value is None:
                return False

            available_season_targets = 0
            for show in shows:
                season_obj = next((s for s in self._seasons_for_show(show) if s.index == season_value), None)
                if not season_obj:
                    continue

                available_season_targets += 1
                library_name = self._item_library_name(show)
                library_key = self._item_library_key(show)
                if not self._is_item_cached_for_library(
                    library_name=library_name,
                    library_key=library_key,
                    uploaded_to_libraries=uploaded_to_libraries,
                    uploaded_to_library_keys=uploaded_to_library_keys,
                ):
                    return False
                # Show re-added since last upload (new ratingKey) — re-apply.
                if self._rating_key_indicates_change(self._item_rating_key(show), uploaded_rating_keys):
                    return False
                # Show re-matched since (same id, new Plex guid): its uploads stayed in the old bundle.
                if self._bundle_moved(self._bundle_tag(show), uploaded_rating_keys):
                    return False
                # The season's own id unseen on a record that has ids: the server re-added this
                # season (Jellyfin keys items by folder path). The event is the evidence, so no
                # baseline here; the webhook job clears the season's record and re-sends.
                season_tag = self._season_tag(self._item_rating_key(show), self._item_rating_key(season_obj))
                if season_tag and uploaded_rating_keys and season_tag not in uploaded_rating_keys:
                    self._single_target_reason = "season_re_added"
                    return False
                # The server no longer shows the season poster we sent (an upgrade re-import cleared it).
                if self._season_poster_needs_reupload(show, season_obj, file_path):
                    return False

            return available_season_targets > 0

        inferred_filter, _reason = self._resolve_target_media_type(
            asset,
            media_type_filter=media_type_filter,
            arr_availability=arr_availability,
            movies_raw=movies_raw,
            shows_raw=shows_raw,
            collections_raw=collections_raw,
        )
        if not inferred_filter:
            return False

        candidate_groups = self._candidate_groups_for_filter(
            inferred_filter, movies_raw, shows_raw, collections_raw
        )

        matched_items: List[Any] = []
        for candidates in candidate_groups:
            deduped_candidates = self._dedupe_plex_items(candidates)
            if deduped_candidates:
                matched_items = deduped_candidates
                break

        if not matched_items:
            return False

        for item in matched_items:
            item_type = str(item.item_type or "").lower()
            # Item removed and re-added (fresh ratingKey) — not cached, re-apply.
            if self._rating_key_indicates_change(self._item_rating_key(item), uploaded_rating_keys):
                return False
            # Item re-matched since (same id, new Plex guid): its uploads stayed in the old bundle.
            if self._bundle_moved(self._bundle_tag(item), uploaded_rating_keys):
                return False
            library_name = self._item_library_name(item)
            library_key = self._item_library_key(item)
            item_cached_for_library = self._is_item_cached_for_library(
                library_name=library_name,
                library_key=library_key,
                uploaded_to_libraries=uploaded_to_libraries,
                uploaded_to_library_keys=uploaded_to_library_keys,
            )

            if item_type == "movie":
                edition_title = self._movie_edition_title(item)
                if edition_title in uploaded_editions and item_cached_for_library:
                    if self._poster_needs_reupload(item, file_path):
                        return False  # the server lost our poster (an upgrade re-import, a reset): send it again
                    continue

                if (
                    edition_title == self.DEFAULT_EDITION_MOVIE
                    and not uploaded_editions
                    and item_cached_for_library
                ):
                    if self._poster_needs_reupload(item, file_path):
                        return False
                    continue

                return False

            if not item_cached_for_library:
                return False
            item_media_type = self._classify_plex_item(item)
            if uploaded_media_types and item_media_type not in uploaded_media_types:
                return False
            if self._poster_needs_reupload(item, file_path):
                return False

        return True

    def _candidate_media_keys(self, title: str, year: Optional[int]) -> set[str]:
        keys = {normalize_titles(title)}
        if year is not None:
            keys.add(normalize_titles(f"{title} ({year})"))
        return keys

    def _target_asset_id_keys(
        self,
        *,
        tmdb_id: Optional[int] = None,
        tvdb_id: Optional[int] = None,
        imdb_id: Optional[str] = None,
    ) -> set[str]:
        id_keys: set[str] = set()
        if isinstance(tmdb_id, int):
            id_keys.add(f"id:tmdb:{tmdb_id}")
        if isinstance(tvdb_id, int):
            id_keys.add(f"id:tvdb:{tvdb_id}")
        if isinstance(imdb_id, str) and imdb_id.strip():
            id_keys.add(f"id:imdb:{imdb_id.strip().lower()}")
        return id_keys

    def _select_local_assets_for_target(
        self,
        all_assets: List[Dict[str, Any]],
        *,
        media_type: str,
        title: str,
        year: Optional[int] = None,
        season_number: Optional[int] = None,
        tmdb_id: Optional[int] = None,
        tvdb_id: Optional[int] = None,
        imdb_id: Optional[str] = None,
        index: Optional[Dict[str, Dict[str, List[Any]]]] = None,
    ) -> List[Dict[str, Any]]:
        media_keys = self._candidate_media_keys(title, year)

        # For collections: source drives often name collections "X Collection"
        # while the destination folder may be just "X" (or vice versa).
        # Add all variants so both naming conventions are matched.
        if media_type == "collection":
            for variant in collection_title_variants(title):
                if variant != title:
                    media_keys |= self._candidate_media_keys(variant, year)

        target_id_keys = self._target_asset_id_keys(tmdb_id=tmdb_id, tvdb_id=tvdb_id, imdb_id=imdb_id)
        if media_type in {"movie", "collection"}:
            # Season posters, cards and the folders holding them are a show's, whatever ids the name carries.
            all_assets = [asset for asset in all_assets if not self._is_series_asset(asset)]

        local_assets = [asset for asset in all_assets if asset.get("media_key") in media_keys]
        id_matched = False
        if target_id_keys:
            id_matched_assets = [
                asset
                for asset in all_assets
                if self._is_the_titles_folder(asset, media_type, target_id_keys, index)
            ]
            if index is not None and media_type in LIBRARY_TYPES:
                id_matched_assets = [a for a in id_matched_assets if not self._is_other_items_folder(a, media_type, index)]
            if id_matched_assets:
                local_assets = id_matched_assets
                id_matched = True

        # Year-based filtering. Only disambiguates title-based matches (e.g.
        # "Hairspray (1988)" vs "(2007)"). A unique ID match is authoritative even
        # when the on-disk folder year disagrees with Plex (e.g. folder "Michael
        # (2025)" vs Plex year 2026), so we must not year-filter ID matches.
        if year is not None and not id_matched:
            local_assets = [
                a for a in local_assets
                if a.get("folder_year") is None or a.get("folder_year") == year
            ]

        # Disambiguate collections vs movies/shows that share a normalized media_key.
        # The convention (from the scanner) is: folder with a year = movie/show,
        # folder without a year = collection. Only applied when multiple assets match.
        if len(local_assets) > 1:
            if media_type == "collection":
                no_year = [a for a in local_assets if a.get("folder_year") is None]
                if no_year:
                    local_assets = no_year
            elif media_type in LIBRARY_TYPES:
                with_year = [a for a in local_assets if a.get("folder_year") is not None]
                if with_year:
                    local_assets = with_year

        local_assets = self._own_instance_folder_assets(local_assets, media_type)

        if media_type in {"movie", "collection"}:
            local_assets = [asset for asset in local_assets if asset.get("asset_type") == "main"]
        elif media_type == "show" and season_number is not None:
            local_assets = [
                asset
                for asset in local_assets
                if asset.get("asset_type") == "season" and asset.get("season_number") == season_number
            ]

        return local_assets

    def _is_the_titles_folder(
        self,
        asset: Dict[str, Any],
        media_type: str,
        target_id_keys: set[str],
        index: Optional[Dict[str, Dict[str, List[Any]]]] = None,
    ) -> bool:
        """A placed file is the wanted title's by its folder's ids. A folder with none, in its name
        or from an Arr, is the title's when the server keeps an item with the wanted ids in a folder
        of that name and year, which is how a full run finds it."""
        own_ids = self._folder_id_keys(asset, media_type)
        if own_ids:
            return bool(target_id_keys & set(own_ids))
        if media_type not in LIBRARY_TYPES:
            return False
        if index is None:
            context = self._preflight_context_cache  # the job's last search
            index = context[2] if context else None
        media_key = str(asset.get("media_key") or "")
        filed = (index or {}).get(TITLE_GROUPS[media_type]) or {}
        if not filed.get(media_key):
            return False
        items = self._resolve_index_candidates(filed, media_key, [], asset.get("folder_year"))
        return any(target_id_keys & set(self._extract_plex_id_keys(item)) for item in items)

    def _folder_id_keys(self, asset: Dict[str, Any], media_type: str) -> List[str]:
        """The ids a placed file has: those in its name, else those its Arr holds for its folder, as in a
        full run. The server may show the title under another name than the folder's (a translated one)."""
        id_keys = self._extract_asset_id_keys(asset)
        if id_keys or media_type not in LIBRARY_TYPES:
            return id_keys
        arr_availability = self._get_arr_availability_index(media_type_filter=media_type)  # kept for the job
        return self._arr_id_keys_for_asset(asset, arr_availability, inferred_filter=media_type)

    def _own_instance_folder_assets(self, assets: List[Dict[str, Any]], media_type: str) -> List[Dict[str, Any]]:
        """A job for one Arr instance keeps to that instance's own placed folder when the title has several."""
        scope = str(self._arr_instance_scope or "").strip().lower()
        if not scope or media_type not in LIBRARY_TYPES:
            return assets
        if len({Path(str(asset.get("path") or "")).parent for asset in assets}) < 2:
            return assets
        self._get_arr_availability_index(media_type_filter=media_type)  # names the instance's folders; kept for the job
        own = [asset for asset in assets if scope in {name.strip().lower() for name in self._asset_arr_instances(asset)}]
        if not own or len(own) == len(assets):
            return assets
        own_folders = {Path(str(asset["path"])).parent.name for asset in own}
        left = sorted({Path(str(asset.get("path") or "")).parent.name for asset in assets} - own_folders)
        said = "|".join(left)
        if said not in self._said_other_folders:
            self._said_other_folders.add(said)
            log_debug(
                LogTags.UPLOADER,
                f"'{self._arr_instance_scope}' sent this, so its own folder '{', '.join(sorted(own_folders))}' is used "
                f"and '{', '.join(left)}' is left to the instance it belongs to",
            )
        return own

    @staticmethod
    def _cards_of_season(assets: List[Dict[str, Any]], season_number: Optional[int]) -> List[Dict[str, Any]]:
        """A season's job takes that season's cards only; item artwork always stays."""
        if season_number is None:
            return assets
        return [asset for asset in assets if asset.get("asset_type") != "episode" or asset.get("season_number") == season_number]

    def clear_upload_cache_for_target(
        self,
        *,
        media_type: str,
        title: str,
        year: Optional[int] = None,
        season_number: Optional[int] = None,
        tmdb_id: Optional[int] = None,
        tvdb_id: Optional[int] = None,
        imdb_id: Optional[str] = None,
    ) -> int:
        """Clear upload records only for assets (posters and artwork) that match a specific webhook target."""
        destination_dir = self._get_destination_dir()
        all_assets = self._get_local_assets(destination_dir)
        all_artwork = self._local_art(destination_dir, artwork=True, cards=True)
        if not all_assets and not all_artwork:
            return 0

        media_type_normalized = media_type.lower().strip()
        target_assets = self._select_local_assets_for_target(
            all_assets,
            media_type=media_type_normalized,
            title=title,
            year=year,
            season_number=season_number,
            tmdb_id=tmdb_id,
            tvdb_id=tvdb_id,
            imdb_id=imdb_id,
        ) if all_assets else []
        # Artwork is per title, so a season target still clears the show's artwork
        target_artwork = self._cards_of_season(self._select_local_assets_for_target(
            all_artwork,
            media_type=media_type_normalized,
            title=title,
            year=year,
            season_number=None,
            tmdb_id=tmdb_id,
            tvdb_id=tvdb_id,
            imdb_id=imdb_id,
        ), season_number) if all_artwork else []

        removed = 0
        for asset in [*target_assets, *target_artwork]:
            file_path = str(asset.get("path") or "")
            if not file_path:
                continue
            deleted = self.db.query(AssetUploadRecord).filter(AssetUploadRecord.file_path == file_path).delete()
            removed += deleted
            self._record_cache.pop(file_path, None)

        if removed > 0:
            self.db.commit()

        return removed

    def get_cached_editions_for_target(
        self,
        *,
        media_type: str,
        title: str,
        year: Optional[int] = None,
        tmdb_id: Optional[int] = None,
        tvdb_id: Optional[int] = None,
        imdb_id: Optional[str] = None,
    ) -> set[str]:
        """Return the union of uploaded editions from DB records for local assets matching this target.

        Only reads the local asset list and DB cache — no Plex API calls are made, so there are no
        timing issues with Plex scan state.
        """
        try:
            destination_dir = self._get_destination_dir()
        except ValueError:
            return set()

        all_assets = self._get_local_assets(destination_dir)
        if not all_assets:
            return set()

        media_type_normalized = media_type.lower().strip()
        target_assets = self._select_local_assets_for_target(
            all_assets,
            media_type=media_type_normalized,
            title=title,
            year=year,
            season_number=None,
            tmdb_id=tmdb_id,
            tvdb_id=tvdb_id,
            imdb_id=imdb_id,
        )

        result: set[str] = set()
        for asset in target_assets:
            record = self._get_uploaded_record(str(asset.get("path") or ""))
            result.update(record.get("uploaded_editions", []))
        return result

    def _get_destination_dir(self) -> Path:
        destination = Path(get_poster_destination(self.db))
        if not destination.exists() or not destination.is_dir():
            raise ValueError(f"Destination directory does not exist: {destination}")

        return destination

    def _get_plex_instances(self) -> List[Dict[str, str]]:
        instances = self._load_json_setting(
            "plex_instances",
            missing_default=[],
            invalid_json_log_level="error",
        )

        if not isinstance(instances, list):
            return []

        valid: List[Dict[str, str]] = []
        for instance in instances:
            name = str(instance.get("name", "")).strip()
            url = str(instance.get("url", "")).strip()
            api_key = str(instance.get("api_key", "")).strip()
            if name and url and api_key:
                valid.append({"name": name, "url": url, "api_key": api_key, "type": instance_type(instance)})
        return valid

    def _get_selected_libraries(
        self,
        plex_instances: List[Dict[str, str]],
    ) -> Tuple[Dict[str, List[Dict[str, Any]]], Optional[str]]:
        configured_instance_names = {instance["name"] for instance in plex_instances}

        override_enabled, override_configs, override_error = self._load_asset_upload_library_override()
        if override_error:
            return {}, override_error

        if override_enabled:
            selected_override = self._extract_selected_libraries(override_configs, configured_instance_names)
            if not selected_override:
                return {}, "No Asset Upload override libraries selected. Configure on the Asset Upload page or disable override."
            return selected_override, None

        invalid_marker = object()
        raw_configs = self._load_json_setting(
            "plex_library_config",
            missing_default=None,
            invalid_default=invalid_marker,
            invalid_json_log_level="warning",
        )
        if raw_configs is None:
            return {}, self.ERROR_NO_LIBRARIES_SELECTED

        if raw_configs is invalid_marker:
            return {}, self.ERROR_INVALID_LIBRARY_CONFIG

        if not isinstance(raw_configs, list):
            return {}, self.ERROR_INVALID_LIBRARY_CONFIG

        selected = self._extract_selected_libraries(raw_configs, configured_instance_names)

        if not selected:
            return {}, self.ERROR_NO_LIBRARIES_SELECTED

        return selected, None

    def _extract_selected_libraries(
        self,
        configs: List[Dict[str, Any]],
        configured_instance_names: set[str],
    ) -> Dict[str, List[Dict[str, Any]]]:
        selected: Dict[str, List[Dict[str, Any]]] = {}
        for config in configs:
            instance_name = str(config.get("instance_name", "")).strip()
            if instance_name not in configured_instance_names:
                continue
            libraries = config.get("libraries", [])
            if not isinstance(libraries, list):
                continue
            enabled_libraries = [lib for lib in libraries if isinstance(lib, dict) and lib.get("enabled", False)]
            if instance_name and enabled_libraries:
                selected[instance_name] = enabled_libraries
        return selected

    def _filter_libraries_for_instance(
        self,
        selected_libraries: Dict[str, List[Dict[str, Any]]],
        arr_instance: Optional[str],
    ) -> Tuple[Dict[str, List[Dict[str, Any]]], Optional[str]]:
        """Restrict selected Plex libraries to those mapped to the firing Arr instance.

        Returns ``(filtered_libraries, error)``. When the instance is unidentified or
        has no mapping configured, the full selected set is returned unchanged (today's
        fan-out behavior). When a mapping exists but resolves to none of the currently
        enabled libraries, an error is returned so the caller surfaces it instead of
        silently uploading nowhere.

        The map is stored under ``asset_upload_instance_library_map`` as
        ``{ "<arr instance>": [ {"plex_instance": "<name>", "library_key": "<key>"}, ... ] }``.
        """
        if not isinstance(arr_instance, str) or not arr_instance.strip():
            return selected_libraries, None

        allowed = self._instance_library_allowance(arr_instance)
        if allowed is None:
            # No mapping for this instance — keep current behavior (all selected libraries).
            return selected_libraries, None

        filtered: Dict[str, List[Dict[str, Any]]] = {}
        for plex_instance, libraries in selected_libraries.items():
            allowed_keys = allowed.get(plex_instance)
            if not allowed_keys:
                continue
            kept = [lib for lib in libraries if str(lib.get("key", "")).strip() in allowed_keys]
            if kept:
                filtered[plex_instance] = kept

        if not filtered:
            return {}, (
                f"Asset Upload instance '{arr_instance}' is routed to libraries that are not "
                "enabled/selected. Update Library Targeting on the Asset Upload page."
            )

        mapped = ", ".join(
            f"{self._instance_server_label(plex_instance)} / {lib.get('title') or lib.get('key')}"
            for plex_instance, libs in filtered.items()
            for lib in libs
        )
        if self._is_news(("map",), f"{arr_instance}: {mapped}"):
            log_info(
                LogTags.UPLOADER,
                f"'{arr_instance}' uploads to {mapped}",
                arr_instance=arr_instance,
                plex_instances=sorted(filtered.keys()),
                libraries=sum(len(libs) for libs in filtered.values()),
            )
        return filtered, None

    def _is_news(self, subject: Tuple[str, ...], text: str) -> bool:
        """True when `text` differs from the last search line logged about `subject` in this job."""
        if self._targeted_said.get(subject) == text:
            return False
        self._targeted_said[subject] = text
        return True

    def _instance_library_allowance(self, arr_instance: str) -> Optional[Dict[str, Set[str]]]:
        """Mapped {plex instance: {library key}} for an Arr instance, configured servers only; None when that leaves no mapping."""
        name = arr_instance.strip()
        if name in self._instance_allowance_cache:
            return self._instance_allowance_cache[name]
        instance_map = self._load_json_setting(
            self.SETTING_INSTANCE_LIBRARY_MAP,
            missing_default={},
            invalid_json_log_level="warning",
        )
        mapping = instance_map.get(name) if isinstance(instance_map, dict) else None
        allowed: Dict[str, Set[str]] = {}
        if isinstance(mapping, list) and mapping:
            configured = {instance["name"] for instance in self._get_plex_instances()}
            for entry in mapping:
                if not isinstance(entry, dict):
                    continue
                plex_instance = str(entry.get("plex_instance", "")).strip()
                library_key = str(entry.get("library_key", "")).strip()
                if plex_instance in configured and library_key:
                    allowed.setdefault(plex_instance, set()).add(library_key)
        self._instance_allowance_cache[name] = allowed or None
        return allowed or None

    def _record_arr_folder(self, arr_instance: str, folder: Any) -> None:
        name = Path(str(folder or "")).name.strip().lower()
        if name and arr_instance:
            self._arr_folder_instances.setdefault(name, set()).add(arr_instance)

    def _asset_arr_instances(self, asset: Dict[str, Any]) -> Set[str]:
        """Arr instances whose media folder name the asset's placed folder mirrors."""
        folder = Path(str(asset.get("path") or "")).parent.name.strip().lower()
        return self._arr_folder_instances.get(folder, set()) if folder else set()

    @staticmethod
    def _item_plex_instance(item: Any) -> str:
        return str(getattr(getattr(item, "client", None), "instance_name", "") or "").strip()

    @staticmethod
    def _item_library_id(item: Any) -> str:
        # "<server>:/library/sections/2", "<server>:2" and "2" all name section 2
        key = str(getattr(item, "library_key", "") or "")
        return key.rsplit(":", 1)[-1].rsplit("/", 1)[-1].strip()

    def _asset_library_allowance(self, asset: Dict[str, Any]) -> Optional[Dict[str, Set[str]]]:
        """Libraries the asset may target, from the Arr instance its folder mirrors; None means no scoping."""
        instances = self._asset_arr_instances(asset)
        if not instances:
            return None
        allowed: Dict[str, Set[str]] = {}
        for instance in sorted(instances):
            allowance = self._instance_library_allowance(instance)
            if allowance is None:
                return None
            for plex_instance, keys in allowance.items():
                allowed.setdefault(plex_instance, set()).update(keys)
        return allowed

    def _scope_candidate_lists(self, asset: Dict[str, Any], *lists: List[Any]) -> Tuple[List[Any], ...]:
        """Drop candidates outside the asset's mapped libraries; if that empties every list, keep them all and warn once."""
        allowed = self._asset_library_allowance(asset)
        if allowed is None or not any(lists):
            return tuple(lists)
        scoped = tuple(
            [item for item in items if self._item_library_id(item) in allowed.get(self._item_plex_instance(item), set())]
            for items in lists
        )
        if not any(scoped):
            label = ", ".join(sorted(self._asset_arr_instances(asset)))
            if label not in self._instance_scope_warned:
                self._instance_scope_warned.add(label)
                log_warning(
                    LogTags.UPLOADER,
                    f"Library Targeting for '{label}' names no library holding a match for {self._asset_label(asset)}; "
                    "using every matched library",
                    arr_instance=label,
                )
            return tuple(lists)
        if sum(len(items) for items in scoped) < sum(len(items) for items in lists):
            self._instance_scoped_paths.add(str(asset.get("path") or ""))
        for items, kept in zip(lists, scoped):
            kept_ids = {id(item) for item in kept}
            for item in items:
                on = id(item) in kept_ids
                (self._routed_to_servers if on else self._routed_off_servers).add(self._item_server_label(item))
                (self._routed_to_places if on else self._routed_off_places).add(self._item_target_label(item))
        return scoped

    def _log_routing_summary(self) -> None:
        if not self._instance_scoped_paths:
            return
        log_info(
            LogTags.UPLOADER,
            f"Library Targeting kept {len(self._instance_scoped_paths):,} asset(s) to their own Arr instance's libraries",
        )
        kept_off = sorted(self._routed_off_servers - self._routed_to_servers)
        if kept_off:
            log_info(
                LogTags.UPLOADER,
                f"None of them upload to {', '.join(kept_off)}: the libraries holding them there are switched off "
                "for their Radarr/Sonarr instance in Library Targeting (Asset Upload page)",
            )

    def _scope_candidates_to_asset(self, asset: Dict[str, Any], items: List[Any]) -> List[Any]:
        return self._scope_candidate_lists(asset, items)[0]

    def _load_asset_upload_library_override(self) -> Tuple[bool, List[Dict[str, Any]], Optional[str]]:
        invalid_marker = object()
        parsed = self._load_json_setting(
            "asset_upload_library_override",
            missing_default=None,
            invalid_default=invalid_marker,
        )
        if parsed is None:
            return False, [], None

        if parsed is invalid_marker:
            return False, [], "Invalid Asset Upload library override configuration. Disable override or save it again on the Asset Upload page."

        if not isinstance(parsed, dict):
            return False, [], "Invalid Asset Upload library override configuration. Disable override or save it again on the Asset Upload page."

        enabled = bool(parsed.get("enabled", False))
        configs = parsed.get("configs", [])
        if configs is None:
            configs = []
        if not isinstance(configs, list):
            return False, [], "Invalid Asset Upload library override configuration. Disable override or save it again on the Asset Upload page."

        return enabled, configs, None

    def _iter_destination_images(self, destination: Path, sides: Optional[List[Path]] = None):
        # Types come from the listing (no per-file stat on a network share); tmp pruned at any depth
        for entry in iter_file_entries(destination, IMAGE_EXTENSIONS, skip_dirs={"tmp"}):
            # An episode's card, a season's background or art under another name is neither a poster nor an item's artwork.
            path = Path(entry.path)
            if not is_side_image(entry.name, None if path.parent == destination else path.parent.name):
                yield path
            elif sides is not None:
                sides.append(path)

    def _discover_local_assets(self, destination: Path) -> List[Dict[str, Any]]:
        assets: List[Dict[str, Any]] = []
        sides: List[Path] = []
        started = time.monotonic()

        for file_path in self._iter_destination_images(destination, sides):
            # Artwork (logo/background/squareart) shares the item folders but must never be
            # uploaded as a poster — it's handled by the separate artwork upload pass.
            if artwork_type_of(file_path.name):
                continue

            if file_path.parent == destination:
                parsed = self._parse_root_file(file_path)
            else:
                parsed = self._parse_asset_folder_file(file_path)

            if parsed:
                assets.append(parsed)

        # Listing order is arbitrary; sort by title, main before seasons, seasons ascending.
        assets.sort(key=self._asset_sort_key)
        self._mark_shadowed_collection_assets(assets)
        cards = [card for card in (self._parse_local_card_file(path, destination) for path in sides) if card]
        self._mark_series_folders(assets, (*assets, *cards))
        cards.sort(key=lambda c: (str(c["media_key"]), c["season_number"], c["episode_number"]))
        self._local_cards_cache[str(destination)] = cards

        log = log_debug if self.quiet_scan_logging else log_info
        log(LogTags.UPLOADER, f"Found {len(assets):,} placed poster(s) under {destination} ({time.monotonic() - started:.1f}s)", count=len(assets))
        return assets

    @staticmethod
    def _asset_sort_key(asset: Dict[str, Any]) -> Tuple[str, int, int]:
        media_key = str(asset.get("media_key") or "")
        is_season = 1 if str(asset.get("asset_type") or "") == "season" else 0
        season_number = asset.get("season_number")
        season_rank = season_number if isinstance(season_number, int) else -1
        return (media_key, is_season, season_rank)

    def _mark_shadowed_collection_assets(
        self, assets: List[Dict[str, Any]], siblings: Sequence[Dict[str, Any]] = ()
    ) -> None:
        # Plex names collections without the suffix: 'The Dark Knight' shares a media key with the movie's year-tagged folder.
        yeared = {
            str(a.get("media_key") or "")
            for a in (*assets, *siblings)
            if a.get("folder_year") is not None
        }
        for asset in assets:
            if asset.get("folder_year") is not None or str(asset.get("media_key") or "") not in yeared:
                continue
            if not self._extract_asset_id_keys(asset):
                asset["shadowed_by_year"] = True

    @staticmethod
    def _mark_series_folders(assets: List[Dict[str, Any]], siblings: Sequence[Dict[str, Any]]) -> None:
        # A folder holding season posters or episode cards is a show's, whatever ids its name carries.
        show_folders = {
            os.path.dirname(str(a.get("path") or ""))
            for a in siblings
            if a.get("folder_name") and a.get("asset_type") in SHOW_PART_TYPES
        }
        if not show_folders:
            return
        for asset in assets:
            if asset.get("folder_name") and os.path.dirname(str(asset.get("path") or "")) in show_folders:
                asset["series_folder"] = True

    @staticmethod
    def _is_series_asset(asset: Dict[str, Any]) -> bool:
        # A season poster or card, a folder holding those, or a {tvdb-} id: never a movie's.
        return (
            asset.get("asset_type") in SHOW_PART_TYPES
            or bool(asset.get("series_folder"))
            or "{tvdb-" in str(asset.get("path") or "").lower()
        )

    @staticmethod
    def _item_named_like_folder(asset: Dict[str, Any], item: Any) -> bool:
        # Same normalized title, and the same year when both the folder and the item carry one.
        if normalize_titles(str(getattr(item, "title", "") or "")) != str(asset.get("media_key") or ""):
            return False
        folder_year = asset.get("folder_year")
        year = getattr(item, "year", None)
        return folder_year is None or year is None or folder_year == year

    def _folder_owner(self, asset: Dict[str, Any], movies: Iterable[Any], shows: Iterable[Any]) -> Optional[str]:
        # TMDB numbers movies and shows apart: when both sections match, the item named like the folder owns it.
        movie = any(self._item_named_like_folder(asset, item) for item in movies)
        show = any(self._item_named_like_folder(asset, item) for item in shows)
        if movie == show:
            return None
        return "movie" if movie else "show"

    def _is_other_items_folder(self, asset: Dict[str, Any], media_type: str, index: Dict[str, Dict[str, List[Any]]]) -> bool:
        tmdb_keys = [key for key in self._extract_asset_id_keys(asset) if key.startswith("id:tmdb:")]
        if not tmdb_keys:
            return False
        movies = [item for key in tmdb_keys for item in index.get("movies", {}).get(key, [])]
        shows = [item for key in tmdb_keys for item in index.get("shows", {}).get(key, [])]
        owner = self._folder_owner(asset, movies, shows)
        return owner is not None and owner != media_type

    @staticmethod
    def _other_items_folder_message(label: str, media_type_filter: Optional[str]) -> str:
        if media_type_filter == "show":
            return f"Skipping {label}: a movie's folder sharing the show's TMDB number"
        return f"Skipping {label}: a show's folder, which never goes onto a movie"

    def _skip_shadowed_collection_asset(
        self, asset: Dict[str, Any], media_counts: Dict[str, int], *, dry_run: bool, kind: str = "poster"
    ) -> AssetOutcome:
        file_path = asset["path"]
        label = self._asset_label(asset)
        log_debug(
            LogTags.UPLOADER,
            f"Skipping collection {kind} {label}: no collection on the server, and a year-tagged folder owns this title",
            file=file_path,
        )
        record = self._get_uploaded_record(file_path)
        misapplied = set(record.get("uploaded_media_types", [])) & {"movies", "shows", "seasons"}
        if misapplied and not dry_run:
            # It reached the movie/show before this guard existed; drop the cache so the item's own files re-apply.
            siblings = [
                a["path"]
                for cached in (*self._local_assets_cache.values(), *self._local_artwork_cache.values())
                for a in cached
                if a.get("media_key") == asset.get("media_key") and a.get("folder_year") is not None
            ]
            paths = [file_path, *siblings]
            self.db.query(AssetUploadRecord).filter(AssetUploadRecord.file_path.in_(paths)).delete(synchronize_session=False)
            self.db.commit()
            for path in paths:
                self._record_cache.pop(path, None)
            log_debug(
                LogTags.UPLOADER,
                f"Cleared upload cache for {len(siblings)} year-tagged file(s) titled like {label}, so the item's own {kind} is re-applied",
                file=file_path,
            )
        return AssetOutcome(0, False, 0, media_counts, skip_reason=self.REASON_COLLECTION_SHADOWED)

    def _parse_asset_folder_file(self, file_path: Path) -> Optional[Dict[str, Any]]:
        folder_name = file_path.parent.name
        folder_key = normalize_titles(folder_name)
        stem = file_path.stem.lower()
        display_name = self._humanize_title(folder_name)

        # Detect whether the folder name has a year — used to disambiguate
        # movies/shows (have year) from collections (no year) when they share
        # the same normalized media_key (e.g. "Men in Black" vs "Men in Black (1997)").
        year_match = re.search(r'\((\d{4})\)', folder_name)
        folder_year: Optional[int] = int(year_match.group(1)) if year_match else None

        if stem.startswith("season"):
            season_number = self._parse_season_number(stem)
            if season_number is None:
                return None
            return {
                "path": str(file_path),
                "media_key": folder_key,
                "display_name": display_name,
                "asset_type": "season",
                "season_number": season_number,
                "folder_year": folder_year,
                "folder_name": folder_name,
            }

        return {
            "path": str(file_path),
            "media_key": folder_key,
            "display_name": display_name,
            "asset_type": "main",
            "season_number": None,
            "folder_year": folder_year,
            "folder_name": folder_name,
        }

    def _parse_root_file(self, file_path: Path) -> Optional[Dict[str, Any]]:
        stem = file_path.stem
        lowered = stem.lower()

        season_number = None
        media_title = stem

        if "_season" in lowered:
            idx = lowered.rfind("_season")
            media_title = stem[:idx]
            season_number = self._parse_season_number(lowered[idx + 1 :])

        year_match = re.search(r'\((\d{4})\)', media_title)
        folder_year: Optional[int] = int(year_match.group(1)) if year_match else None

        return {
            "path": str(file_path),
            "media_key": normalize_titles(media_title),
            "display_name": self._humanize_title(media_title),
            "asset_type": "season" if season_number is not None else "main",
            "season_number": season_number,
            "folder_year": folder_year,
        }

    def _parse_season_number(self, value: str) -> Optional[int]:
        digits = "".join(ch for ch in value if ch.isdigit())
        if not digits:
            return None
        try:
            return int(digits)
        except ValueError:
            return None

    def _is_artwork_upload_enabled(self) -> bool:
        setting = get_setting(self.db, self.SETTING_UPLOAD_ARTWORK)
        return bool(setting and str(setting.value).strip().lower() in ("true", "1", "yes", "on"))

    def _is_card_upload_enabled(self) -> bool:
        setting = get_setting(self.db, self.SETTING_UPLOAD_CARDS)
        return bool(setting and str(setting.value).strip().lower() in ("true", "1", "yes", "on"))

    def _discover_local_artwork(self, destination: Path) -> List[Dict[str, Any]]:
        """Discover placed artwork files (logo/background/squareart) in the destination.

        Produces the same asset shape as poster discovery plus an ``artwork_type`` key, so
        the existing Plex-matching helpers apply unchanged. Artwork is per-title (no seasons).
        """
        assets: List[Dict[str, Any]] = []
        started = time.monotonic()
        for file_path in self._iter_destination_images(destination):
            parsed = self._parse_local_artwork_file(file_path, destination)
            if parsed:
                assets.append(parsed)
        assets.sort(key=lambda a: (str(a.get("media_key") or ""), str(a.get("artwork_type") or "")))
        # A movie folder may hold only a poster, so the poster list supplies year-tagged siblings too.
        posters = self._local_assets_cache.get(str(destination)) or []
        self._mark_shadowed_collection_assets(assets, posters)
        self._mark_series_folders(assets, (*posters, *(self._local_cards_cache.get(str(destination)) or [])))
        log = log_debug if self.quiet_scan_logging else log_info
        log(LogTags.UPLOADER, f"Found {len(assets):,} placed artwork file(s) under {destination} ({time.monotonic() - started:.1f}s)", count=len(assets))
        return assets

    def _parse_local_card_file(self, file_path: Path, destination: Path) -> Optional[Dict[str, Any]]:
        """An episode's card: 'S01E01.jpg' in its show's folder, flat 'Show (2020)_S01E01.jpg'."""
        numbers = card_numbers(file_path.name)
        if numbers is None:
            return None
        folder_name: Optional[str] = None
        if file_path.parent == destination:
            base = card_flat_base(file_path.name)
            if base is None:
                return None
        else:
            base = file_path.parent.name
            folder_name = base
        year_match = re.search(r'\((\d{4})\)', base)
        return {
            "path": str(file_path),
            "media_key": normalize_titles(base),
            "display_name": self._humanize_title(base),
            "asset_type": "episode",
            "season_number": numbers[0],
            "episode_number": numbers[1],
            "folder_year": int(year_match.group(1)) if year_match else None,
            "folder_name": folder_name,
            "artwork_type": IMAGE_KIND_CARD,
        }

    def _parse_local_artwork_file(self, file_path: Path, destination: Path) -> Optional[Dict[str, Any]]:
        artwork_type = artwork_type_of(file_path.name)
        if not artwork_type:
            return None
        folder_name: Optional[str] = None
        if file_path.parent == destination:
            # Flat naming: "Title (Year) {tmdb-1}-square.png" — strip the subtype suffix.
            base = artwork_flat_base(file_path.name)
            if base is None:
                return None
        else:
            # Nested: the item folder name carries the title/year/ids.
            base = file_path.parent.name
            folder_name = base
        year_match = re.search(r'\((\d{4})\)', base)
        return {
            "path": str(file_path),
            "media_key": normalize_titles(base),
            "display_name": self._humanize_title(base),
            "asset_type": "main",
            "season_number": None,
            "folder_year": int(year_match.group(1)) if year_match else None,
            "folder_name": folder_name,
            "artwork_type": artwork_type,
        }

    def _connect_media_server_client(self, instance: Dict[str, str], *, attempts: int = 1) -> Optional[MediaServerClient]:
        """A client for a server that answered for its libraries, else None. A server that does
        not answer is asked SERVER_ASK_ATTEMPTS times, SERVER_ASK_WAIT_SECONDS apart: inside this
        call when `attempts` says so (full runs), else across the searches of a job (webhooks,
        which search every few seconds and go on with the other servers in between)."""
        name = instance["name"]
        label = server_label(instance_type(instance), name)
        asked, last_at = self._server_asks.get(name, (0, 0.0))
        too_soon = attempts == 1 and time.monotonic() - last_at < self.SERVER_ASK_WAIT_SECONDS
        if asked and (asked >= self.SERVER_ASK_ATTEMPTS or too_soon):
            self._unanswered_servers[name] = label
            return None
        problem = ""
        for attempt in range(1, attempts + 1):
            client, problem = self._ask_media_server(instance)
            if client is not None:
                self._server_asks.pop(name, None)
                self._unanswered_servers.pop(name, None)
                self._targeted_said.pop(("answer", name), None)
                self._record_server_identity(client)
                return client
            if attempt < attempts:
                log_warning(
                    LogTags.UPLOADER,
                    f"{problem}. Asking again in {self.SERVER_ASK_WAIT_SECONDS}s (attempt {attempt} of {attempts})",
                )
                time.sleep(self.SERVER_ASK_WAIT_SECONDS)
        self._server_asks[name] = (asked + 1 if attempts == 1 else self.SERVER_ASK_ATTEMPTS, time.monotonic())
        self._unanswered_servers[name] = label
        if self._is_news(("answer", name), problem):
            log_error(LogTags.UPLOADER, problem + (f". Skipped for this run after {attempts} attempts" if attempts > 1 else ""))
        return None

    def _still_asking(self, instance_name: str) -> bool:
        """A server that did not answer has asks left in this job."""
        return self._server_asks.get(instance_name, (0, 0.0))[0] < self.SERVER_ASK_ATTEMPTS

    @staticmethod
    def _ask_media_server(instance: Dict[str, str]) -> Tuple[Optional[MediaServerClient], str]:
        """(client, "") for a server that connects and lists its libraries, else (None, what went wrong)."""
        try:
            client = create_media_server_client(instance, raise_on_error=True)
        except Exception as e:
            return None, f"Failed to connect to {server_type_label(instance_type(instance))} instance '{instance['name']}': {e}"
        try:
            client.require_libraries()
        except Exception as e:
            return None, f"{server_label(instance_type(instance), instance['name'])} did not answer when asked for its libraries: {e}"
        return client, ""

    def _record_server_identity(self, client: MediaServerClient) -> None:
        """Persist server_id → instance name/type so cache entries can show which server
        a stored library key belongs to (the key prefixes alone are opaque)."""
        if not client.server_id:
            return
        try:
            setting = get_setting(self.db, "media_server_id_map")
            data = json.loads(setting.value) if setting and setting.value else {}
            if not isinstance(data, dict):
                data = {}
            entry = {
                "name": client.instance_name or "",
                "type": client.server_type,
                # Library titles by local key, for cache-entry labels
                "libraries": {str(l.key): l.title for l in client.get_libraries()},
            }
            if data.get(client.server_id) == entry:
                return
            data[client.server_id] = entry
            upsert_setting(self.db, "media_server_id_map", json.dumps(data))
            # upsert_setting only stages; commit now so a later connect can't stage a duplicate key
            self.db.commit()
        except Exception:  # nosec B110
            # Display-only metadata — never fail a run over it; roll back so later commits still work
            try:
                self.db.rollback()
            except Exception:  # nosec B110
                pass

    def _build_plex_index(
        self,
        plex_instances: List[Dict[str, str]],
        selected_libraries: Dict[str, List[Dict[str, Any]]],
    ) -> Tuple[Dict[str, Dict[str, List[Any]]], List[Dict[str, Any]]]:
        index: Dict[str, Dict[str, List[Any]]] = {section: {} for section in MEDIA_GROUPS}
        library_totals: List[Dict[str, Any]] = []
        self._unanswered_servers = {}
        self._run_clients = {}

        for instance in plex_instances:
            instance_name = instance["name"]
            allowed = selected_libraries.get(instance_name)
            if not allowed:
                log_info(LogTags.UPLOADER, f"{server_label(instance_type(instance), instance_name)} has no library selected for this upload; skipped")
                continue
            client = self._connect_media_server_client(instance, attempts=self.SERVER_ASK_ATTEMPTS)
            if client is None:
                continue
            self._run_clients[instance_name] = client

            # Jellyfin box sets are server-global — index them once per instance
            per_library_collections = client.supports(CAP_PER_LIBRARY_COLLECTIONS)
            instance_collections_indexed = False
            for library in client.get_libraries():
                if not self._is_section_allowed(library, allowed):
                    continue
                if library.type not in LIBRARY_TYPES:
                    continue

                if per_library_collections or not instance_collections_indexed:
                    collection_count = self._index_collections(client, library, index["collections"])
                    instance_collections_indexed = True
                else:
                    collection_count = 0

                if library.type == "movie":
                    movie_count, idless = self._index_movies(client, library, index["movies"])
                    self._warn_idless_library(instance_name, str(library.title), "movie", movie_count, idless)
                    library_totals.append(
                        {
                            "instance": instance_name,
                            "library": str(library.title),
                            "section_type": "movie",
                            "items": movie_count,
                            "collections": collection_count,
                            "no_ids": len(idless),
                        }
                    )
                else:
                    show_count, idless = self._index_shows(client, library, index["shows"])
                    self._warn_idless_library(instance_name, str(library.title), "show", show_count, idless)
                    library_totals.append(
                        {
                            "instance": instance_name,
                            "library": str(library.title),
                            "section_type": "show",
                            "items": show_count,
                            "collections": collection_count,
                            "no_ids": len(idless),
                        }
                    )

            # One line per server so mixed Plex/Jellyfin runs show what came from where
            instance_totals = [t for t in library_totals if t["instance"] == instance_name]
            log_info(
                LogTags.UPLOADER,
                f"Indexed {server_type_label(instance_type(instance))} '{instance_name}': "
                f"{sum(t['items'] for t in instance_totals if t['section_type'] == 'movie'):,} movies, "
                f"{sum(t['items'] for t in instance_totals if t['section_type'] == 'show'):,} shows, "
                f"{sum(t['collections'] for t in instance_totals):,} collections "
                f"across {len(instance_totals)} librar{'y' if len(instance_totals) == 1 else 'ies'}",
            )

        log_info(
            LogTags.UPLOADER,
            "Built media server index",
            movies=len(index["movies"]),
            shows=len(index["shows"]),
            collections=len(index["collections"]),
            instances=sorted({t["instance"] for t in library_totals}),
        )
        return index, library_totals

    def _build_plex_index_targeted(
        self,
        plex_instances: List[Dict[str, str]],
        selected_libraries: Dict[str, List[Dict[str, Any]]],
        *,
        tmdb_id: Optional[int] = None,
        tvdb_id: Optional[int] = None,
        imdb_id: Optional[str] = None,
        title: Optional[str] = None,
        year: Optional[int] = None,
        media_type: Optional[str] = None,
        server_attempts: int = 1,
    ) -> Tuple[Dict[str, Dict[str, List[Any]]], List[Dict[str, Any]]]:
        """Build a minimal Plex index scoped to a single title/ID.

        Resolves each provider id through the client's external-id lookup
        rather than iterating the entire library.  Falls back to a title search
        when no GUID results are found (e.g. legacy Plex agents).  If the
        targeted search yields nothing at all the caller should fall back to
        ``_build_plex_index``.
        """
        # Build the ordered set of provider ids to try (client searches tmdb → tvdb → imdb).
        provider_ids: Dict[str, str] = {}
        if isinstance(tmdb_id, int):
            provider_ids["tmdb"] = str(tmdb_id)
        if isinstance(tvdb_id, int):
            provider_ids["tvdb"] = str(tvdb_id)
        if isinstance(imdb_id, str) and imdb_id.strip():
            provider_ids["imdb"] = imdb_id.strip()

        media_type_normalized = str(media_type or "").lower().strip()
        section_types: set[str] = set()
        if media_type_normalized in {"movie"}:
            section_types = {"movie"}
        elif media_type_normalized == "show":
            section_types = {"show"}
        else:
            section_types = set(LIBRARY_TYPES)

        index: Dict[str, Dict[str, List[Any]]] = {section: {} for section in MEDIA_GROUPS}
        quiet = self.quiet_targeted_logging
        library_totals: List[Dict[str, Any]] = []
        found_any = False
        found_in: List[str] = []
        # Server → libraries searched; a server searched without a hit is still expected to hold the item
        searched: Dict[str, List[str]] = {}
        hit_instances: Set[str] = set()
        # Server → libraries that hold the item while the server still loads its details
        loading_in: Dict[str, List[str]] = {}
        self._unanswered_servers = {}

        for instance in plex_instances:
            instance_name = instance["name"]
            allowed = selected_libraries.get(instance_name)
            if not allowed:
                if self._is_news(("search", instance_name), "not selected"):
                    log_debug(
                        LogTags.UPLOADER,
                        f"Targeted search: {server_label(instance_type(instance), instance_name)} has no library selected for this upload; skipped",
                        instance=instance_name,
                    )
                continue
            # A server that does not answer stays expected to hold the item, like one that has not scanned it
            client = self._connect_media_server_client(instance, attempts=server_attempts)
            if client is None:
                continue

            for library in client.get_libraries():
                if not self._is_section_allowed(library, allowed):
                    continue
                if library.type not in section_types:
                    continue
                searched.setdefault(instance_name, []).append(str(library.title))

                started = time.monotonic()
                # --- Provider-id search; per library, first matching id wins. Title/year
                # are hints for servers without id search (Jellyfin); Plex ignores them ---
                section_items: List[Any] = client.find_by_provider_ids(
                    provider_ids, library.type, library_keys=[library.key], title=title, year=year
                )
                matched_by = "id" if section_items else ""

                # --- Title fallback (legacy agents or no GUID results) ---
                other_titles: List[Any] = []
                if not section_items and title:
                    title_results = client.find_by_title(title, library.type, library_keys=[library.key])
                    # A sequel, a remake or a name that only resembles it: its own ids say it is another title
                    other_titles = [item for item in title_results if self._is_another_title(item, provider_ids, title, year)]
                    title_results = [item for item in title_results if not any(item is other for other in other_titles)]
                    # Narrow by year when available to reduce false positives.
                    if isinstance(year, int) and title_results:
                        title_results = [
                            item for item in title_results
                            if getattr(item, "year", None) == year
                        ] or title_results
                    section_items.extend(title_results)
                    if section_items:
                        matched_by = "title"

                # A line about this library is logged when it differs from the last one logged about it.
                # The looks of a wait (quiet) leave the INFO lines to the search that follows the wait
                said_key = (instance_name, str(library.title))
                stale: List[Any] = []
                if (
                    section_items
                    and library.type == "movie"
                    and self._expected_movie_file
                    and getattr(client, "server_type", "") == "jellyfin"
                ):
                    section_items, stale = self._split_stale_jellyfin_movies(section_items)
                    if stale and not quiet and self._is_news(("stale", *said_key), "stale"):
                        old_names = sorted({self._file_name(p) for item in stale for p in (item.paths or [])})
                        log_info(
                            LogTags.UPLOADER,
                            f"{server_label(instance_type(instance), instance_name)} / {library.title} still has the old file "
                            f"for {title or 'the item'}; waiting for it to scan in the new one",
                        )
                        log_debug(
                            LogTags.UPLOADER,
                            f"Old file(s): {', '.join(repr(n) for n in old_names)}; Radarr imported '{self._expected_movie_file}'",
                            instance=instance_name,
                            library=str(library.title),
                            title=title,
                            old_files=old_names,
                            expected_file=self._expected_movie_file,
                        )
                    if section_items:
                        # Says in the log that the imported file was checked for, and how that came out
                        where = f"{server_label(instance_type(instance), instance_name)} / {library.title}"
                        has_path = any(getattr(item, "paths", None) for item in section_items)
                        if self._is_news(("file", *said_key), "listed" if has_path else "no path"):
                            log_debug(
                                LogTags.UPLOADER,
                                f"{where} lists {title or 'the item'} under the imported file '{self._expected_movie_file}'"
                                if has_path
                                else f"{where} gave no file path for {title or 'the item'}, so it could not be compared with the "
                                     f"imported file '{self._expected_movie_file}'",
                            )
                    else:
                        self._targeted_said.pop(("file", *said_key), None)
                if not stale:
                    self._targeted_said.pop(("stale", *said_key), None)

                # Reading or changing a new Plex item before its details are loaded damages them
                loading = [item for item in section_items if getattr(item, "loading", False)]
                if loading:
                    section_items = [item for item in section_items if not getattr(item, "loading", False)]
                    loading_in.setdefault(instance_name, []).append(str(library.title))
                    if not quiet and self._is_news(("loading", *said_key), "loading"):
                        log_info(
                            LogTags.UPLOADER,
                            f"{server_label(instance_type(instance), instance_name)} / {library.title} is still loading the details of "
                            f"{f'{title} ({year})' if title and isinstance(year, int) else title or 'the item'}; "
                            "leaving it alone until that finishes",
                        )
                else:
                    self._targeted_said.pop(("loading", *said_key), None)

                if section_items:
                    outcome = f"{len(section_items)} match{'' if len(section_items) == 1 else 'es'} by {matched_by}"
                elif loading:
                    outcome = f"{len(loading)} match{'' if len(loading) == 1 else 'es'} still loading on the server"
                elif stale:
                    outcome = f"{len(stale)} stale match{'' if len(stale) == 1 else 'es'} on the old file; waiting for the rescan"
                elif other_titles:
                    names = ", ".join(f"{item.title} ({item.year})" if getattr(item, "year", None) else str(item.title) for item in other_titles[:3])
                    outcome = f"no match by id; {names} left out, another title by its ids"
                else:
                    outcome = "no match by id or title"
                if self._is_news(("search", *said_key), outcome):
                    log_debug(
                        LogTags.UPLOADER,
                        f"Targeted search: {instance_name} / {library.title}: {outcome} in {time.monotonic() - started:.1f}s",
                        instance=instance_name,
                        library=str(library.title),
                        provider_ids=provider_ids,
                        title=title,
                        year=year,
                        matches=len(section_items),
                        matched_by=matched_by or None,
                    )

                if not section_items:
                    continue

                found_any = True
                section_title = str(library.title)
                found_in.append(f"{server_label(instance_type(instance), instance_name)} / {section_title}")
                hit_instances.add(instance_name)

                if library.type == "movie":
                    indexed = 0
                    for movie in section_items:
                        key = self._movie_folder_key(movie)
                        if key:
                            index["movies"].setdefault(key, []).append(movie)
                        for id_key in self._extract_plex_id_keys(movie):
                            index["movies"].setdefault(id_key, []).append(movie)
                        indexed += 1
                    library_totals.append({
                        "instance": instance_name,
                        "library": section_title,
                        "section_type": "movie",
                        "items": indexed,
                        "collections": 0,
                    })
                elif library.type == "show":
                    indexed = 0
                    for show in section_items:
                        key = self._show_folder_key(show)
                        if key:
                            index["shows"].setdefault(key, []).append(show)
                        for id_key in self._extract_plex_id_keys(show):
                            index["shows"].setdefault(id_key, []).append(show)
                        indexed += 1
                    library_totals.append({
                        "instance": instance_name,
                        "library": section_title,
                        "section_type": "show",
                        "items": indexed,
                        "collections": 0,
                    })

            if instance_name not in searched:
                if self._is_news(("search", instance_name), "no library"):
                    log_debug(
                        LogTags.UPLOADER,
                        f"Targeted search: {server_label(instance_type(instance), instance_name)} has no selected "
                        f"{'/'.join(sorted(section_types))} library; skipped",
                        instance=instance_name,
                    )

        self._targeted_found_in = list(found_in)
        # A server loading the item is waited for even beside a library that already has it
        unanswered = self._unanswered_servers
        pending_instances = [
            instance for instance in plex_instances
            if (instance["name"] in unanswered and self._still_asking(instance["name"])) or instance["name"] in loading_in
            or (instance["name"] in searched and instance["name"] not in hit_instances)
        ]
        self._targeted_pending_instance_names = [instance["name"] for instance in pending_instances]
        pending_labels = {
            instance["name"]: unanswered.get(instance["name"]) or (
                f"{server_label(instance_type(instance), instance['name'])} / "
                f"{', '.join(loading_in.get(instance['name']) or searched[instance['name']])}"
            )
            for instance in pending_instances
        }
        self._targeted_pending_servers = list(pending_labels.values())
        self._targeted_loading_servers = [label for name, label in pending_labels.items() if name in loading_in]
        if found_any and not quiet:
            item_label = f"{title} ({year})" if title and isinstance(year, int) else str(title or "item")
            not_scanned = [
                label for name, label in pending_labels.items() if name not in loading_in and name not in unanswered
            ]
            pending_note = (f"; not on {', '.join(not_scanned)} yet" if not_scanned else "") + (
                f"; {', '.join(self._targeted_loading_servers)} still loading it" if self._targeted_loading_servers else ""
            ) + (f"; {', '.join(unanswered.values())} did not answer" if unanswered else "")
            log_info(
                LogTags.UPLOADER,
                f"Found {item_label} on {', '.join(found_in)}{pending_note}",
                movies=len(index["movies"]),
                shows=len(index["shows"]),
                provider_ids=provider_ids,
                title=title,
                instances=sorted({t["instance"] for t in library_totals}),
                pending_servers=list(self._targeted_pending_servers),
            )
        return (index, library_totals) if found_any else ({}, [])

    def prepare_webhook_context(
        self,
        *,
        tmdb_id: Optional[int] = None,
        tvdb_id: Optional[int] = None,
        imdb_id: Optional[str] = None,
        title: Optional[str] = None,
        year: Optional[int] = None,
        media_type: Optional[str] = None,
        allow_full_fallback: bool = True,
        arr_instance: Optional[str] = None,
        only_instances: Optional[Sequence[str]] = None,
        ask_again: bool = False,
    ) -> Optional[str]:
        """Build and cache a targeted Plex index for a webhook job. ``only_instances`` limits
        the search to those servers (a retry for servers that had not scanned the item yet;
        the others were settled by the earlier attempt). ``ask_again`` is for a job with no
        retry loop of its own: a server that does not answer is asked again inside this call.

        Must be called before ``is_single_target_fully_cached``,
        ``is_series_show_poster_cached``, and ``run_single_upload`` so that all
        three share the same pre-built index without redundant full-library scans.

        Returns an error string if the context cannot be built, or ``None`` on
        success.
        """
        try:
            destination_dir: Optional[Path] = self._get_destination_dir()
        except Exception:
            # destination_dir is validated separately per-operation; falling
            # through here with None lets the subsequent cache/upload checks
            # fail gracefully on their own.
            destination_dir = None

        plex_instances = self._get_plex_instances()

        if not plex_instances:
            return self.ERROR_NO_PLEX_INSTANCES
        if only_instances:
            wanted = set(only_instances)
            plex_instances = [inst for inst in plex_instances if inst.get("name") in wanted] or plex_instances

        selected_libraries, selected_libraries_error = self._get_selected_libraries(plex_instances)
        if selected_libraries_error:
            return selected_libraries_error

        # Scope the upload to the libraries the firing Arr instance feeds. Unmapped
        # instances (or no map configured) keep the full selected set unchanged.
        selected_libraries, instance_scope_error = self._filter_libraries_for_instance(
            selected_libraries, arr_instance
        )
        if instance_scope_error:
            return instance_scope_error

        # Try targeted search first.
        index, library_totals = self._build_plex_index_targeted(
            plex_instances,
            selected_libraries,
            tmdb_id=tmdb_id,
            tvdb_id=tvdb_id,
            imdb_id=imdb_id,
            title=title,
            year=year,
            media_type=media_type,
            server_attempts=self.SERVER_ASK_ATTEMPTS if ask_again else 1,
        )

        # Fall back to full index when targeted search found nothing (legacy agents).
        if not index:
            if allow_full_fallback:
                log_info(
                    LogTags.UPLOADER,
                    "Targeted index: no results — falling back to full library index",
                    title=title,
                    media_type=media_type,
                )
                index, library_totals = self._build_plex_index(plex_instances, selected_libraries)
                # The full index speaks for every server; nothing is pending behind a scan now
                self._targeted_pending_servers = []
                self._targeted_loading_servers = []
                if not index or not library_totals:
                    return self.ERROR_INDEX_BUILD_FAILED
            else:
                if not self.quiet_targeted_logging:
                    log_debug(
                        LogTags.UPLOADER,
                        "Targeted index: no results — will retry with targeted search",
                        title=title,
                        media_type=media_type,
                    )
                self._preflight_context_cache = (None, destination_dir, {section: {} for section in MEDIA_GROUPS}, [])
                return None

        self._preflight_context_cache = (None, destination_dir, index, library_totals)
        return None

    def _is_section_allowed(self, section: Any, allowed: List[Dict[str, Any]]) -> bool:
        section_key = str(getattr(section, "key", ""))
        section_title = str(getattr(section, "title", ""))

        for library in allowed:
            if str(library.get("key", "")) == section_key:
                return True
            if str(library.get("title", "")) == section_title:
                return True
        return False

    def _register_for_locks(self, client: Any, library_key: Any, kind: str, items: List[MediaServerItem], *, replace: bool = False) -> None:
        """Plex items the run may check: their poster locks are fetched per library, in
        batches, the first time one of them is checked. `replace` starts the group over."""
        if getattr(client, "server_type", "") != "plex" or not items:
            return
        server_id = str(getattr(client, "server_id", "") or "")
        group = f"{server_id}:{library_key}:{kind}"
        if replace:
            self._lock_groups[group] = list(items)
            self._lock_groups_fetched.discard(group)
        else:
            self._lock_groups.setdefault(group, []).extend(items)
        for item in items:
            self._lock_group_of[f"{server_id}:{item.item_id}"] = group

    def _index_movies(self, client: MediaServerClient, library: Any, movie_index: Dict[str, List[Any]]) -> Tuple[int, List[Any]]:
        """(items indexed, items carrying no provider id at all)."""
        indexed = 0
        idless: List[Any] = []
        try:
            movies = client.get_library_items(library.key)
            self._register_for_locks(client, library.key, "movie", movies)
            for movie in movies:
                key = self._movie_folder_key(movie)
                if key:
                    movie_index.setdefault(key, []).append(movie)
                id_keys = self._extract_plex_id_keys(movie)
                for id_key in id_keys:
                    movie_index.setdefault(id_key, []).append(movie)
                indexed += 1
                if not id_keys:
                    idless.append(movie)
        except Exception as e:
            log_warning(LogTags.UPLOADER, f"Failed indexing movie section '{library.title}': {e}")
        return indexed, idless

    def _index_shows(self, client: MediaServerClient, library: Any, show_index: Dict[str, List[Any]]) -> Tuple[int, List[Any]]:
        """(items indexed, items carrying no provider id at all)."""
        indexed = 0
        idless: List[Any] = []
        try:
            shows = client.get_library_items(library.key)
            self._register_for_locks(client, library.key, "show", shows)
            for show in shows:
                key = self._show_folder_key(show)
                if key:
                    show_index.setdefault(key, []).append(show)
                id_keys = self._extract_plex_id_keys(show)
                for id_key in id_keys:
                    show_index.setdefault(id_key, []).append(show)
                indexed += 1
                if not id_keys:
                    idless.append(show)
        except Exception as e:
            log_warning(LogTags.UPLOADER, f"Failed indexing show section '{library.title}': {e}")
        return indexed, idless

    @staticmethod
    def _warn_idless_library(instance_name: str, library_title: str, kind: str, indexed: int, idless: List[Any]) -> None:
        if not idless:
            return
        log_warning(
            LogTags.UPLOADER,
            f"{instance_name} / {library_title}: {len(idless):,} of {indexed:,} {kind}s carry no TMDB/TVDB/IMDb id "
            "— posters reach them only by folder name or title, and season posters are withheld",
            instance=instance_name, library=library_title, no_ids=len(idless), items=indexed,
        )
        for index, item in enumerate(idless):
            log = log_warning if index < IDLESS_DETAIL_LIMIT else log_debug
            log(LogTags.UPLOADER, f"    {idless_item_label(item)}", media_title=item.title)
        if len(idless) > IDLESS_DETAIL_LIMIT:
            log_warning(
                LogTags.UPLOADER,
                f"    ... and {len(idless) - IDLESS_DETAIL_LIMIT} more (enable debug logging for the full list)",
            )

    def _index_collections(self, client: MediaServerClient, library: Any, collection_index: Dict[str, List[Any]]) -> int:
        indexed = 0
        try:
            for collection in client.get_collections(library.key):
                key = normalize_titles(collection.title)
                collection_index.setdefault(key, []).append(collection)
                indexed += 1
        except Exception as e:
            log_warning(LogTags.UPLOADER, f"Failed indexing collections for '{library.title}': {e}")
        return indexed

    @staticmethod
    def _title_year_key(item: Any) -> Optional[str]:
        """Normalized fallback key from an item's title (and year when present)."""
        title = item.title
        year = item.year
        if title and year:
            return normalize_titles(f"{title} ({year})")
        if title:
            return normalize_titles(str(title))
        return None

    def _is_another_title(self, item: Any, wanted_ids: Dict[str, str], title: str, year: Optional[int]) -> bool:
        """A name-search hit that is not the title asked for: its own ids disagree with the wanted
        ones, and it is not of the wanted year under the wanted name or in the wanted folder."""
        if not provider_ids_conflict(wanted_ids, getattr(item, "provider_ids", None) or {}):
            return False
        if isinstance(year, int) and getattr(item, "year", None) != year:
            return True
        filed_under = self._show_folder_key(item) if getattr(item, "item_type", "") == "show" else self._movie_folder_key(item)
        names = {normalize_titles(str(name)) for name in (getattr(item, "title", None), getattr(item, "original_title", None)) if name}
        return normalize_titles(title) not in names | {filed_under}

    def _movie_folder_key(self, movie: MediaServerItem) -> Optional[str]:
        try:
            part_file = movie.paths[0]
            return normalize_titles(Path(part_file).parent.name)
        except Exception:
            return self._title_year_key(movie)

    def _show_folder_key(self, show: MediaServerItem) -> Optional[str]:
        # The client fills show paths (Plex: batch metadata; Jellyfin: the listing itself)
        try:
            if show.paths:
                return normalize_titles(Path(show.paths[0]).name)
        except Exception:
            pass
        return self._title_year_key(show)

    @contextmanager
    def _one_shrunk_copy(self, file_path: str):
        """While open, an oversized file is shrunk once and that copy serves every server it goes to."""
        self._shrunk[file_path] = None
        try:
            yield
        finally:
            copy = self._shrunk.pop(file_path, None)
            if copy and os.path.exists(copy):
                try:
                    os.remove(copy)
                except OSError:
                    pass

    @contextmanager
    def _upload_ready(self, file_path: str):
        """Yield a path safe to upload: the original, or a downscaled temp copy when the image
        is too large for Plex (which 500s on very large images). Gated on longest side AND file
        size (~10MB, the threshold Kometa flags). The temp copy is removed on exit, or with the
        file's _one_shrunk_copy when one is open."""
        shared = file_path in self._shrunk
        if shared and self._shrunk[file_path]:
            yield self._shrunk[file_path]
            return
        try:
            from PIL import Image
            with Image.open(file_path) as im:
                width, height = im.size
                fmt = im.format
            file_size = os.path.getsize(file_path)
        except Exception:
            yield file_path  # unreadable / not an image — let Plex decide
            return

        if max(width, height) <= self.MAX_UPLOAD_DIMENSION and file_size <= self.MAX_UPLOAD_BYTES:
            yield file_path
            return

        tmp_path = None
        try:
            fd, tmp_path = tempfile.mkstemp(suffix=os.path.splitext(file_path)[1] or ".png")
            os.close(fd)
            save_kwargs = {"quality": 95} if fmt == "JPEG" else {}
            # Cap the longest side, then shrink further if the encoded file is still too large
            # (e.g. a dense PNG under the dimension cap but over the byte cap).
            longest = min(max(width, height), self.MAX_UPLOAD_DIMENSION)
            new_size = (width, height)
            for _ in range(6):
                scale = longest / max(width, height)
                new_size = (max(1, round(width * scale)), max(1, round(height * scale)))
                with Image.open(file_path) as im:
                    im.resize(new_size, Image.LANCZOS).save(tmp_path, format=fmt, **save_kwargs)
                if os.path.getsize(tmp_path) <= self.MAX_UPLOAD_BYTES or longest <= 1000:
                    break
                longest = int(longest * 0.85)
            log_info(
                LogTags.UPLOADER,
                f"Downscaled oversized image {width}x{height} ({file_size // 1024} KB) -> "
                f"{new_size[0]}x{new_size[1]} ({os.path.getsize(tmp_path) // 1024} KB) before upload",
                file=file_path,
            )
            if shared:
                self._shrunk[file_path] = tmp_path
            yield tmp_path
        finally:
            if tmp_path and os.path.exists(tmp_path) and self._shrunk.get(file_path) != tmp_path:
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass

    def _upload_asset(
        self,
        asset: Dict[str, Any],
        index: Dict[str, Dict[str, List[Any]]],
        dry_run: bool,
        media_type_filter: Optional[str] = None,
        arr_availability: Optional[Dict[str, Any]] = None,
        remove_overlay_label: bool = False,
    ) -> AssetOutcome:
        media_key = asset["media_key"]
        file_path = asset["path"]
        asset_label = self._asset_label(asset)
        asset_id_keys = self._extract_asset_id_keys(asset)
        if not asset_id_keys and arr_availability:
            arr_inferred = media_type_filter
            asset_id_keys = self._arr_id_keys_for_asset(asset, arr_availability, inferred_filter=arr_inferred)
        media_counts = self._empty_media_upload_counts()
        uploaded_record = self._get_uploaded_record(file_path)
        uploaded_to_libraries = set(uploaded_record.get("uploaded_to_libraries", []))
        uploaded_to_library_keys = set(uploaded_record.get("uploaded_to_library_keys", []))
        uploaded_rating_keys = set(uploaded_record.get("uploaded_to_rating_keys", []))
        uploaded_editions = set(uploaded_record.get("uploaded_editions", []))
        uploaded_media_types = set(uploaded_record.get("uploaded_media_types", []))

        folder_year = asset.get("folder_year")
        folder_name = asset.get("folder_name")
        movies_raw, shows_raw, collections_raw = self._scope_candidate_lists(
            asset,
            self._resolve_index_candidates(index["movies"], media_key, asset_id_keys, folder_year, folder_name),
            self._resolve_index_candidates(index["shows"], media_key, asset_id_keys, folder_year, folder_name),
            self._resolve_index_candidates(index["collections"], media_key, asset_id_keys, folder_year),
        )

        if asset["asset_type"] == "season":
            shows = self._dedupe_plex_items(shows_raw)
            # A show reached ONLY through its folder name carries no ids, so its season numbering
            # can't be checked against the poster set's (an AniDB-numbered HAMA show): keep seasons
            # off it. Shows the title+year path already returned keep their seasons as before.
            unverified: List[Any] = []
            if folder_name and any(not (getattr(show, "provider_ids", None) or {}) for show in shows):
                baseline = self._dedupe_plex_items(
                    self._scope_candidates_to_asset(asset, self._resolve_index_candidates(index["shows"], media_key, asset_id_keys, folder_year))
                )
                baseline_ids = {id(show) for show in baseline}
                unverified = [
                    show for show in shows
                    if not (getattr(show, "provider_ids", None) or {}) and id(show) not in baseline_ids
                ]
            if unverified:
                skip_ids = {id(show) for show in unverified}
                shows = [show for show in shows if id(show) not in skip_ids]
                if media_key not in self._logged_unverified_season_keys:
                    self._logged_unverified_season_keys.add(media_key)
                    labels = ", ".join(self._library_labels_for_items(unverified)) or "the server"
                    log_debug(
                        LogTags.UPLOADER,
                        f"Season posters for '{asset.get('display_name') or media_key}' withheld on {labels}: "
                        "the item carries no ids, so its season numbering can't be verified",
                        file=file_path,
                    )
                if not shows:
                    return AssetOutcome(0, False, 0, media_counts, skip_reason="season_numbering_unverified")
            if not shows:
                # Undownloaded shows are absent from Plex because of that — blame *arr,
                # not the match, so seasons agree with the show's own poster.
                available, unavailable_reason = self._asset_has_arr_availability(
                    asset, "show", arr_availability, asset_id_keys=asset_id_keys,
                )
                if media_key not in self._logged_missing_show_keys:
                    self._logged_missing_show_keys.add(media_key)
                    show_label = str(asset.get("display_name") or media_key)
                    cause = "Sonarr reports no downloaded episodes" if not available else "no server show match"
                    log_debug(
                        LogTags.UPLOADER,
                        f"Season posters for '{show_label}' can't be applied yet: {cause}",
                        file=file_path,
                    )
                return AssetOutcome(
                    0, False, 0, media_counts,
                    skip_reason=(
                        "not_downloaded" if not available
                        else self._diagnose_no_match(index, media_key, asset_id_keys, folder_year)
                    ),
                )

            uploaded = 0
            cached_skips = 0
            for show in shows:
                season_number = asset["season_number"]
                library_name = self._item_library_name(show)
                library_key = self._item_library_key(show)
                # The show's ratingKey says whether the show was re-added; the season itself is
                # looked up so its poster on the server can be checked (one seasons() call per show).
                rating_key = self._item_rating_key(show)
                rating_key_changed = self._rating_key_indicates_change(rating_key, uploaded_rating_keys)
                season_obj = next((s for s in self._seasons_for_show(show) if s.index == season_number), None)
                season_key = self._item_rating_key(season_obj) if season_obj else None
                season_tag = self._season_tag(rating_key, season_key)
                season_changed = self._season_key_indicates_change(rating_key, season_key, uploaded_rating_keys)
                bundle_tag = self._bundle_tag(show)
                bundle_moved = self._bundle_moved(bundle_tag, uploaded_rating_keys)
                if not rating_key_changed and not season_changed and not bundle_moved and self._is_item_cached_for_library(
                    library_name=library_name,
                    library_key=library_key,
                    uploaded_to_libraries=uploaded_to_libraries,
                    uploaded_to_library_keys=uploaded_to_library_keys,
                ) and not self._season_poster_needs_reupload(show, season_obj, file_path, persist=not dry_run):
                    for key in (rating_key, season_tag):
                        self._record_rating_key_if_new(
                            file_path,
                            key,
                            uploaded_rating_keys,
                            dry_run=dry_run,
                            library_name=library_name,
                            library_key=library_key,
                            media_type="seasons",
                        )
                    self._note_bundle(file_path, bundle_tag, uploaded_rating_keys, dry_run=dry_run)
                    cached_skips += 1
                    self._tally_target(show, "posters", "current")
                    log_debug(
                        LogTags.UPLOADER,
                        f"Skipping cached upload for {self._describe_show_with_season(show.title, season_number)} → {self._item_target_label(show)}",
                        file=file_path,
                    )
                    continue
                if not season_obj:
                    continue
                if season_changed:
                    log_info(
                        LogTags.UPLOADER,
                        f"{self._describe_show_with_season(show.title, season_number)} was re-added on {self._item_target_label(show)} (new id) — applying its poster again",
                        file=file_path,
                    )
                if bundle_moved:
                    self._said_rematched(show, self._describe_plex_item(show), file_path)
                if dry_run:
                    log_info(
                        LogTags.UPLOADER,
                        f"Dry run: Uploaded Poster for {self._describe_show_with_season(show.title, season_number)} → {self._item_target_label(show)}",
                        file=file_path,
                        asset=asset_label,
                    )
                    self._tally_target(show, "posters", "uploaded")
                    uploaded += 1
                    media_counts["seasons"] += 1
                    continue
                with self._upload_ready(file_path) as up_path:
                    self._client_upload(season_obj, IMAGE_KIND_POSTER, up_path, source=file_path, parent=show)
                self._drop_file_cache(file_path)
                self._pause(self.upload_delay_ms / 2000.0)
                if remove_overlay_label:
                    self._remove_overlay_label_if_present(season_obj, file_path=file_path)
                self._tally_target(show, "posters", "uploaded")
                uploaded += 1
                media_counts["seasons"] += 1
                if library_name:
                    uploaded_to_libraries.add(library_name)
                if library_key:
                    uploaded_to_library_keys.add(library_key)
                if rating_key:
                    uploaded_rating_keys.add(rating_key)
                if season_tag:
                    uploaded_rating_keys.add(season_tag)
                self._mark_uploaded(
                    file_path,
                    library_name=library_name,
                    library_key=library_key,
                    media_type="seasons",
                    rating_key=rating_key,
                    season_key=season_key,
                    bundle_tag=bundle_tag,
                )
                log_info(
                    LogTags.UPLOADER,
                    f"Uploaded Poster for {self._describe_show_with_season(show.title, season_number)} → {self._item_target_label(show)}",
                    file=file_path,
                    asset=asset_label,
                )
            if uploaded == 0 and cached_skips == 0 and asset.get("season_number") is not None:
                library_labels = self._library_labels_for_items(shows)
                libraries_text = ", ".join(library_labels) if library_labels else "the server"
                log_debug(
                    LogTags.UPLOADER,
                    f"No Season {int(asset['season_number']):02} found in {libraries_text} for {asset.get('display_name', media_key)}",
                    file=file_path,
                )
                return AssetOutcome(
                    uploaded, True, len(shows), media_counts, seasons_missing=1,
                    waiting=self._waiting_entry(shows, f"Season {int(asset['season_number']):02}"),
                )
            if uploaded > 0:
                self._note_year_discrepancy(asset, shows, asset_id_keys, file_path)
            return AssetOutcome(uploaded, True, len(shows), media_counts)

        inferred_filter, resolution_reason = self._resolve_target_media_type(
            asset,
            media_type_filter=media_type_filter,
            arr_availability=arr_availability,
            movies_raw=movies_raw,
            shows_raw=shows_raw,
            collections_raw=collections_raw,
        )
        if not inferred_filter:
            if resolution_reason == self.REASON_COLLECTION_SHADOWED:
                return self._skip_shadowed_collection_asset(asset, media_counts, dry_run=dry_run)
            if resolution_reason == self.REASON_OTHER_ITEMS_FOLDER:
                log_info(LogTags.UPLOADER, self._other_items_folder_message(asset_label, media_type_filter), file=file_path)
                return AssetOutcome(0, False, 0, media_counts, skip_reason=self.REASON_OTHER_ITEMS_FOLDER)
            if resolution_reason:
                log_info(
                    LogTags.UPLOADER,
                    f"Skipping ambiguous no-ID asset: {asset_label} ({resolution_reason})",
                    file=file_path,
                )
                return AssetOutcome(0, False, 0, media_counts, skip_reason="type_unresolved")
            self._log_unmatched(f"No server match for asset: {asset_label}", file=file_path)
            return AssetOutcome(
                0, False, 0, media_counts,
                skip_reason=self._diagnose_no_match(index, media_key, asset_id_keys, folder_year),
            )

        available, unavailable_reason = self._asset_has_arr_availability(
            asset,
            inferred_filter,
            arr_availability,
            asset_id_keys=asset_id_keys,
        )
        if not available:
            log_info(
                LogTags.UPLOADER,
                f"Skipping unavailable asset: {asset_label} ({unavailable_reason})",
                file=file_path,
            )
            return AssetOutcome(0, False, 0, media_counts, skip_reason="not_downloaded")
        candidate_groups = self._candidate_groups_for_filter(
            inferred_filter, movies_raw, shows_raw, collections_raw
        )

        matched_items: List[Any] = []
        for candidates in candidate_groups:
            deduped_candidates = self._dedupe_plex_items(candidates)
            if deduped_candidates:
                matched_items = deduped_candidates
                break

        if not matched_items:
            self._log_unmatched(
                f"No server match for asset: {asset_label} (inferred_filter={inferred_filter}, "
                f"movies_raw={len(movies_raw)}, shows_raw={len(shows_raw)}, collections_raw={len(collections_raw)})",
                file=file_path,
            )
            return AssetOutcome(
                0, False, 0, media_counts,
                skip_reason=self._diagnose_no_match(index, media_key, asset_id_keys, folder_year),
            )

        for item in matched_items:
            if not (getattr(item, "provider_ids", None) or {}):
                log_debug(
                    LogTags.UPLOADER,
                    f"Matched {self._item_server_label(item)} '{item.title}' in "
                    f"{self._item_library_name(item) or 'library'} by folder name or title (item carries no ids)",
                    file=file_path,
                )

        if inferred_filter == "movie":
            matched_items, waiting = self._apply_expected_edition(matched_items, asset_label, file_path)
            if waiting:
                return AssetOutcome(0, False, 0, media_counts, skip_reason="edition_pending")

        if inferred_filter == "movie" and uploaded_editions:
            live_editions = {self._movie_edition_title(m) for m in matched_items}
            stale_editions = uploaded_editions - live_editions
            # An edition is only gone when this job sees every library the poster went to. A webhook
            # for one Arr instance sees that instance's libraries; the other cut sits out of view.
            seen_keys = {self._item_library_key(m) for m in matched_items}
            seen_names = {self._item_library_name(m) for m in matched_items}
            out_of_view = (uploaded_to_library_keys - seen_keys) if uploaded_to_library_keys else (uploaded_to_libraries - seen_names)
            if stale_editions and out_of_view:
                log_debug(
                    LogTags.UPLOADER,
                    f"Edition(s) {sorted(stale_editions)} of {asset_label} are not in the libraries this job covers; "
                    f"the poster also went to {len(out_of_view)} other librar{'y' if len(out_of_view) == 1 else 'ies'}, so nothing is taken as gone",
                    file=file_path,
                )
                stale_editions = set()
            if stale_editions:
                log_info(
                    LogTags.UPLOADER,
                    f"Edition change for {asset_label}: cached edition(s) {sorted(stale_editions)} no longer "
                    f"on Plex (live: {sorted(live_editions)}); re-uploading current edition(s)",
                    file=file_path,
                )
                # The record goes, so ask now whether a Jellyfin item already on it lost our poster
                for known in matched_items:
                    if isinstance(getattr(known, "native", None), dict) and self._item_rating_key(known) in uploaded_rating_keys:
                        self._server_poster_changed(known, file_path, persist=False)
                if not dry_run:
                    self.db.query(AssetUploadRecord).filter(AssetUploadRecord.file_path == file_path).delete()
                    self.db.commit()
                    self._record_cache.pop(file_path, None)
                uploaded_to_libraries = set()
                uploaded_to_library_keys = set()
                uploaded_rating_keys = set()
                uploaded_editions = set()
                uploaded_media_types = set()

        uploaded = 0
        for item in matched_items:
            item_label = self._describe_plex_item(item)
            item_type = str(item.item_type or "").lower()
            item_media_type = self._classify_plex_item(item)
            library_name = self._item_library_name(item)
            library_key = self._item_library_key(item)
            item_cached_for_library = self._is_item_cached_for_library(
                library_name=library_name,
                library_key=library_key,
                uploaded_to_libraries=uploaded_to_libraries,
                uploaded_to_library_keys=uploaded_to_library_keys,
            )
            rating_key = self._item_rating_key(item)
            rating_key_changed = self._rating_key_indicates_change(rating_key, uploaded_rating_keys)
            bundle_tag = self._bundle_tag(item)
            bundle_moved = self._bundle_moved(bundle_tag, uploaded_rating_keys)
            item_already_applied = item_cached_for_library and not rating_key_changed and not bundle_moved

            if item_type == "movie":
                edition_title = self._movie_edition_title(item)
                if edition_title in uploaded_editions and item_already_applied and not self._poster_needs_reupload(item, file_path, persist=not dry_run):
                    self._record_rating_key_if_new(
                        file_path,
                        rating_key,
                        uploaded_rating_keys,
                        dry_run=dry_run,
                        library_name=library_name,
                        library_key=library_key,
                        edition_title=edition_title,
                        media_type="movies",
                    )
                    self._note_bundle(file_path, bundle_tag, uploaded_rating_keys, dry_run=dry_run)
                    self._tally_target(item, "posters", "current")
                    log_debug(
                        LogTags.UPLOADER,
                        f"Skipping cached upload for {item_label}{self._edition_tag(item)} → {self._item_target_label(item)}",
                        file=file_path,
                    )
                    continue

                if (
                    edition_title == self.DEFAULT_EDITION_MOVIE
                    and not uploaded_editions
                    and item_already_applied
                    and not self._poster_needs_reupload(item, file_path, persist=not dry_run)
                ):
                    if rating_key:
                        uploaded_rating_keys.add(rating_key)
                    self._mark_uploaded(
                        file_path,
                        library_name=library_name,
                        library_key=library_key,
                        edition_title=edition_title,
                        media_type="movies",
                        rating_key=rating_key,
                        bundle_tag=bundle_tag,
                    )
                    uploaded_editions.add(edition_title)
                    self._tally_target(item, "posters", "current")
                    log_debug(
                        LogTags.UPLOADER,
                        f"Skipping cached upload for {item_label} → {self._item_target_label(item)}",
                        file=file_path,
                    )
                    continue
            else:
                if item_already_applied and (not uploaded_media_types or item_media_type in uploaded_media_types) and not self._poster_needs_reupload(item, file_path, persist=not dry_run):
                    self._record_rating_key_if_new(
                        file_path,
                        rating_key,
                        uploaded_rating_keys,
                        dry_run=dry_run,
                        library_name=library_name,
                        library_key=library_key,
                        media_type=item_media_type,
                    )
                    self._note_bundle(file_path, bundle_tag, uploaded_rating_keys, dry_run=dry_run)
                    log_debug(
                        LogTags.UPLOADER,
                        f"Skipping cached upload for {item_label} → {self._item_target_label(item)}",
                        file=file_path,
                    )
                    self._tally_target(item, "posters", "current")
                    continue

            if bundle_moved:
                self._said_rematched(item, item_label, file_path)
            if dry_run:
                log_info(
                    LogTags.UPLOADER,
                    f"Dry run: Uploaded Poster for {item_label}{self._edition_tag(item)} → {self._item_target_label(item)}",
                    file=file_path,
                    asset=asset_label,
                )
                self._tally_target(item, "posters", "uploaded")
                uploaded += 1
                media_counts[item_media_type] += 1
                continue
            with self._upload_ready(file_path) as up_path:
                self._client_upload(item, IMAGE_KIND_POSTER, up_path, source=file_path)
            self._drop_file_cache(file_path)
            self._pause(self.upload_delay_ms / 1000.0)
            if remove_overlay_label:
                self._remove_overlay_label_if_present(item, file_path=file_path)
            self._tally_target(item, "posters", "uploaded")
            uploaded += 1
            media_counts[item_media_type] += 1
            if library_name:
                uploaded_to_libraries.add(library_name)
            if library_key:
                uploaded_to_library_keys.add(library_key)
            if rating_key:
                uploaded_rating_keys.add(rating_key)
            if item_type == "movie":
                edition_title = self._movie_edition_title(item)
                uploaded_editions.add(edition_title)
                self._mark_uploaded(
                    file_path,
                    library_name=library_name,
                    library_key=library_key,
                    edition_title=edition_title,
                    media_type="movies",
                    rating_key=rating_key,
                    bundle_tag=bundle_tag,
                )
            else:
                self._mark_uploaded(
                    file_path,
                    library_name=library_name,
                    library_key=library_key,
                    media_type=item_media_type,
                    rating_key=rating_key,
                    bundle_tag=bundle_tag,
                )
            log_info(LogTags.UPLOADER, f"Uploaded Poster for {item_label}{self._edition_tag(item)} → {self._item_target_label(item)}", file=file_path, asset=asset_label)

        if uploaded > 0:
            self._note_year_discrepancy(asset, matched_items, asset_id_keys, file_path)

        return AssetOutcome(uploaded, True, len(matched_items), media_counts)

    def _arr_not_downloaded_reason(
        self,
        asset: Dict[str, Any],
        arr_availability: Optional[Dict[str, Any]],
        asset_id_keys: List[str],
    ) -> Optional[str]:
        """*arr's wording when it reports nothing downloaded, else None. Asks both
        namespaces since a missing item usually can't be resolved to movie-vs-show."""
        # Collections carry neither year nor ids; without one, don't claim *arr's answer
        # (an "Alien" collection would inherit the undownloaded movie's label).
        if not arr_availability:
            return None
        if asset.get("folder_year") is None and not asset_id_keys:
            return None
        for media_filter in LIBRARY_TYPES:
            available, reason = self._asset_has_arr_availability(
                asset, media_filter, arr_availability, asset_id_keys=asset_id_keys,
            )
            if not available:
                return reason or "not downloaded"
        return None

    def _diagnose_no_match(
        self,
        index: Dict[str, Dict[str, List[Any]]],
        media_key: str,
        asset_id_keys: List[str],
        folder_year: Optional[int],
    ) -> str:
        """Split "nothing in Plex" from "in Plex under a different year"."""
        if folder_year is None:
            return "no_plex_match"
        for section in MEDIA_GROUPS:
            index_map = index.get(section) or {}
            pool: List[Any] = []
            for id_key in asset_id_keys:
                pool.extend(index_map.get(id_key, []))
            pool.extend(index_map.get(media_key, []))
            if pool and not any(getattr(item, "year", None) == folder_year for item in pool):
                return "year_mismatch"
        return "no_plex_match"

    def _artwork_items(
        self,
        asset: Dict[str, Any],
        index: Dict[str, Dict[str, List[Any]]],
        arr_availability: Optional[Dict[str, Any]],
    ) -> Tuple[List[Any], Optional[str], Optional[str]]:
        """(server items an artwork file belongs to, its resolved media type, why none resolved)."""
        media_key = asset["media_key"]
        asset_id_keys = self._extract_asset_id_keys(asset)
        if not asset_id_keys and arr_availability:
            # As for posters: a folder with no ids in its name takes the ids its Arr holds.
            asset_id_keys = self._arr_id_keys_for_asset(asset, arr_availability)
        folder_year = asset.get("folder_year")
        folder_name = asset.get("folder_name")
        movies_raw, shows_raw, collections_raw = self._scope_candidate_lists(
            asset,
            self._resolve_index_candidates(index["movies"], media_key, asset_id_keys, folder_year, folder_name),
            self._resolve_index_candidates(index["shows"], media_key, asset_id_keys, folder_year, folder_name),
            self._resolve_index_candidates(index["collections"], media_key, asset_id_keys, folder_year),
        )
        inferred_filter, resolution_reason = self._resolve_target_media_type(
            asset,
            media_type_filter=None,
            # Same index posters use; without it movie-vs-show ties are unresolvable.
            arr_availability=arr_availability,
            movies_raw=movies_raw,
            shows_raw=shows_raw,
            collections_raw=collections_raw,
        )
        if not inferred_filter:
            return [], None, resolution_reason
        for candidates in self._candidate_groups_for_filter(inferred_filter, movies_raw, shows_raw, collections_raw):
            deduped = self._dedupe_plex_items(candidates)
            if deduped:
                return deduped, inferred_filter, None
        return [], inferred_filter, None

    def _is_artwork_cached_for_targets(
        self,
        asset: Dict[str, Any],
        *,
        index: Dict[str, Dict[str, List[Any]]],
        arr_availability: Optional[Dict[str, Any]],
    ) -> bool:
        """The skip rule of `_upload_artwork_asset`, asked ahead of a job: the record and the item's id decide."""
        kind = str(asset.get("artwork_type") or "")
        if kind == IMAGE_KIND_CARD:
            return self._is_card_cached_for_targets(asset, index=index, arr_availability=arr_availability)
        items, _inferred_filter, _reason = self._artwork_items(asset, index, arr_availability)
        if not items:
            return False
        record = self._get_uploaded_record(str(asset.get("path") or ""))
        uploaded_to_libraries = set(record.get("uploaded_to_libraries", []))
        uploaded_to_library_keys = set(record.get("uploaded_to_library_keys", []))
        uploaded_rating_keys = set(record.get("uploaded_to_rating_keys", []))
        for item in items:
            if not self._item_supports_image_kind(item, kind):
                continue
            if not self._is_item_cached_for_library(
                library_name=self._item_library_name(item),
                library_key=self._item_library_key(item),
                uploaded_to_libraries=uploaded_to_libraries,
                uploaded_to_library_keys=uploaded_to_library_keys,
            ):
                return False
            if (
                self._rating_key_indicates_change(self._item_rating_key(item), uploaded_rating_keys)
                or self._bundle_moved(self._bundle_tag(item), uploaded_rating_keys)
                or self._server_lost(item)
            ):
                return False
        return True

    def _upload_artwork_asset(
        self,
        asset: Dict[str, Any],
        index: Dict[str, Dict[str, List[Any]]],
        dry_run: bool,
        arr_availability: Optional[Dict[str, Any]] = None,
    ) -> AssetOutcome:
        """Upload one artwork file (logo/background/squareart) to its matched Plex item(s).

        Reuses the poster path's Plex matching, edition rule and per-file dedupe; simpler
        because artwork has no seasons and pushes via the client's subtype-specific upload.
        """
        artwork_type = str(asset.get("artwork_type") or "")
        if artwork_type == IMAGE_KIND_CARD:
            return self._upload_card_asset(asset, index, dry_run, arr_availability=arr_availability)
        if artwork_type not in self.ARTWORK_KINDS:
            return AssetOutcome(0, False, 0, {})

        file_path = asset["path"]
        media_key = asset["media_key"]
        asset_label = self._asset_label(asset)
        asset_id_keys = self._extract_asset_id_keys(asset)
        folder_year = asset.get("folder_year")
        matched_items, inferred_filter, resolution_reason = self._artwork_items(asset, index, arr_availability)

        def _no_match_outcome() -> AssetOutcome:
            """Explain a miss. *arr is asked only here, never before matching — it
            spans both namespaces and would otherwise veto a real Plex match."""
            reason = self._arr_not_downloaded_reason(asset, arr_availability, asset_id_keys)
            if reason:
                log_info(
                    LogTags.UPLOADER,
                    f"Skipping unavailable {artwork_type}: {asset_label} ({reason})",
                    file=file_path,
                )
                return AssetOutcome(0, False, 0, {}, skip_reason="not_downloaded")
            self._log_unmatched(f"No server match for {artwork_type}: {asset_label}", file=file_path)
            return AssetOutcome(
                0, False, 0, {},
                skip_reason=self._diagnose_no_match(index, media_key, asset_id_keys, folder_year),
            )

        if not inferred_filter:
            if resolution_reason == self.REASON_COLLECTION_SHADOWED:
                return self._skip_shadowed_collection_asset(asset, {}, dry_run=dry_run, kind=artwork_type)
            if not resolution_reason:
                return _no_match_outcome()
            self._log_unmatched(
                f"Skipping ambiguous no-ID {artwork_type}: {asset_label} ({resolution_reason})",
                file=file_path,
            )
            return AssetOutcome(0, False, 0, {}, skip_reason="type_unresolved")

        if not matched_items:
            return _no_match_outcome()
        held_back = False  # an edition's copy this file is for is still awaited
        if inferred_filter == "movie":
            found = len(matched_items)
            matched_items, waiting = self._apply_expected_edition(matched_items, asset_label, file_path)
            if waiting:
                return AssetOutcome(0, False, 0, {}, skip_reason="edition_pending")
            held_back = bool(self._edition_pending_on) and len(matched_items) < found

        record = self._get_uploaded_record(file_path)
        uploaded_to_libraries = set(record.get("uploaded_to_libraries", []))
        uploaded_to_library_keys = set(record.get("uploaded_to_library_keys", []))
        uploaded_rating_keys = set(record.get("uploaded_to_rating_keys", []))

        uploaded = current = 0
        for item in matched_items:
            item_label = self._describe_plex_item(item)
            if not self._item_supports_image_kind(item, artwork_type):
                log_debug(
                    LogTags.UPLOADER,
                    f"Skipping {artwork_type} for {item_label}: not supported on {self._item_target_label(item)}",
                    file=file_path,
                )
                continue
            item_media_type = self._classify_plex_item(item)
            library_name = self._item_library_name(item)
            library_key = self._item_library_key(item)
            rating_key = self._item_rating_key(item)
            rating_key_changed = self._rating_key_indicates_change(rating_key, uploaded_rating_keys)
            cached = self._is_item_cached_for_library(
                library_name=library_name,
                library_key=library_key,
                uploaded_to_libraries=uploaded_to_libraries,
                uploaded_to_library_keys=uploaded_to_library_keys,
            )
            bundle_tag = self._bundle_tag(item)
            bundle_moved = self._bundle_moved(bundle_tag, uploaded_rating_keys)
            server_lost = cached and not rating_key_changed and self._server_lost(item)
            if server_lost:
                log_debug(
                    LogTags.UPLOADER,
                    f"{self._item_target_label(item)} had lost our poster for {item_label}, so its {artwork_type} goes up again too",
                    file=file_path,
                )
            if cached and not rating_key_changed and not bundle_moved and not server_lost:
                self._record_rating_key_if_new(
                    file_path, rating_key, uploaded_rating_keys, dry_run=dry_run,
                    library_name=library_name, library_key=library_key, media_type=item_media_type,
                )
                self._note_bundle(file_path, bundle_tag, uploaded_rating_keys, dry_run=dry_run)
                log_debug(LogTags.UPLOADER, f"Skipping cached {artwork_type} for {item_label}{self._edition_tag(item)} → {self._item_target_label(item)}", file=file_path)
                self._tally_target(item, "artwork", "current")
                current += 1
                continue
            if cached and bundle_moved:
                self._said_rematched(item, item_label, file_path)
            if dry_run:
                log_info(LogTags.UPLOADER, f"Dry run: Uploaded {artwork_type} for {item_label}{self._edition_tag(item)} → {self._item_target_label(item)}", file=file_path, asset=asset_label)
                self._tally_target(item, "artwork", "uploaded")
                uploaded += 1
                continue
            with self._upload_ready(file_path) as up_path:
                self._client_upload(item, artwork_type, up_path)
            self._drop_file_cache(file_path)
            self._pause(self.upload_delay_ms / 1000.0)
            self._tally_target(item, "artwork", "uploaded")
            uploaded += 1
            if library_name:
                uploaded_to_libraries.add(library_name)
            if library_key:
                uploaded_to_library_keys.add(library_key)
            if rating_key:
                uploaded_rating_keys.add(rating_key)
            self._mark_uploaded(
                file_path, library_name=library_name, library_key=library_key,
                media_type=item_media_type, rating_key=rating_key, bundle_tag=bundle_tag,
            )
            log_info(LogTags.UPLOADER, f"Uploaded {artwork_type} for {item_label}{self._edition_tag(item)} → {self._item_target_label(item)}", file=file_path, asset=asset_label)

        if not uploaded and not current and held_back:
            return AssetOutcome(0, False, 0, {}, skip_reason="edition_pending")  # no server took it or has it: only the awaited copy can
        return AssetOutcome(uploaded, True, len(matched_items), {})

    def _card_shows(self, asset: Dict[str, Any], index: Dict[str, Dict[str, List[Any]]],
                    arr_availability: Optional[Dict[str, Any]]) -> Tuple[List[Any], Optional[str]]:
        """(shows an episode card belongs to, why none). A show reached only through its folder
        name carries no ids, so its numbering can't be checked: it gets no cards, like season posters."""
        media_key = asset["media_key"]
        asset_id_keys = self._extract_asset_id_keys(asset)
        if not asset_id_keys and arr_availability:
            asset_id_keys = self._arr_id_keys_for_asset(asset, arr_availability, inferred_filter="show")
        folder_year, folder_name = asset.get("folder_year"), asset.get("folder_name")
        found = self._dedupe_plex_items(self._scope_candidates_to_asset(
            asset, self._resolve_index_candidates(index["shows"], media_key, asset_id_keys, folder_year, folder_name)))
        shows = found
        if folder_name and any(not (getattr(show, "provider_ids", None) or {}) for show in found):
            baseline = {id(show) for show in self._dedupe_plex_items(self._scope_candidates_to_asset(
                asset, self._resolve_index_candidates(index["shows"], media_key, asset_id_keys, folder_year)))}
            shows = [show for show in found if (getattr(show, "provider_ids", None) or {}) or id(show) in baseline]
        if shows:
            return shows, None
        if found:
            return [], "season_numbering_unverified"
        available, _why = self._asset_has_arr_availability(asset, "show", arr_availability, asset_id_keys=asset_id_keys)
        return [], "not_downloaded" if not available else self._diagnose_no_match(index, media_key, asset_id_keys, folder_year)

    def _episodes_of(self, show: MediaServerItem) -> Dict[Tuple[int, int], MediaServerItem]:
        """A show's episodes by (season, episode), listed once per run."""
        key = f"{getattr(show.client, 'server_id', '') or ''}:{show.item_id}"
        cached = self._episode_list_cache.get(key)
        if cached is None:
            cached = {}
            try:
                with self._off_turn():
                    listed = show.client.get_episodes(show)
                for episode in listed:
                    if episode.season_index is not None and episode.index is not None:
                        cached.setdefault((int(episode.season_index), int(episode.index)), episode)
            except Exception as e:
                log_debug(LogTags.UPLOADER, f"Episode listing for {show.title} on {self._item_target_label(show)} failed: {e}")
            self._episode_list_cache[key] = cached
        return cached

    def cards_awaiting_scan(self, episodes: Iterable[Tuple[int, int]], *, title: str, year: Optional[int] = None,
                            tmdb_id: Optional[int] = None, tvdb_id: Optional[int] = None,
                            imdb_id: Optional[str] = None) -> Dict[str, List[str]]:
        """The show's placed cards, of the given episodes, that a server holding the show cannot
        take yet: {'S02E05': ["Jellyfin 'main'"]}. A server has an episode when any of its
        copies of the show lists it."""
        wanted = {(int(season), int(number)) for season, number in episodes}
        error, destination, index, _totals = self._prepare_upload_context()
        if not wanted or error or destination is None or index is None:
            return {}
        cards = self._select_local_assets_for_target(
            self._get_local_cards(destination), media_type="show", title=title, year=year, season_number=None,
            tmdb_id=tmdb_id, tvdb_id=tvdb_id, imdb_id=imdb_id,
        )
        arr_availability = self._get_arr_availability_index(media_type_filter="show")
        waiting: Dict[str, List[str]] = {}
        for card in cards:
            if card.get("asset_type") != "episode":
                continue
            number = (int(card["season_number"]), int(card["episode_number"]))
            if number not in wanted:
                continue
            listed: Dict[str, bool] = {}
            for show in self._card_shows(card, index, arr_availability)[0]:
                server = self._item_server_label(show) or "media server"
                listed[server] = listed.get(server, False) or number in self._episodes_of(show)
            missing = sorted(server for server, has in listed.items() if not has)
            if missing:
                waiting[card_key(*number)] = missing
        return waiting

    def card_coverage(self) -> List[Dict[str, Any]]:
        """Every show of the upload libraries with the episodes its server lists and the ones
        that have a card file placed: [{title, year, provider_ids, episodes, carded}], numbers as
        (season, episode). Episodes come from one listing per library."""
        error, destination, index, _totals = self._prepare_upload_context()
        if error or destination is None or index is None:
            raise RuntimeError(str((error or {}).get("error") or "the media servers could not be read"))
        rows: Dict[str, Dict[str, Any]] = {}
        by_library: Dict[Tuple[int, str], List[MediaServerItem]] = {}
        for items in index["shows"].values():
            for show in items:
                key = f"{getattr(show.client, 'server_id', '') or ''}:{show.item_id}"
                if key in rows or show.client is None:
                    continue
                rows[key] = {"title": show.title, "year": show.year, "provider_ids": dict(show.provider_ids or {}), "episodes": set(), "carded": set()}
                by_library.setdefault((id(show.client), str(show.library_key or "")), []).append(show)
        for (_client, library_key), shows in by_library.items():
            client = shows[0].client
            server_id = getattr(client, "server_id", "") or ""
            try:
                with self._off_turn():
                    listed = client.get_library_episodes(library_key)
            except Exception as e:
                log_warning(LogTags.UPLOADER, f"Could not list the episodes of {self._item_target_label(shows[0])}: {e}")
                continue
            for episode in listed:
                row = rows.get(f"{server_id}:{episode.show_id}")
                if row is not None and episode.season_index is not None and episode.index is not None:
                    row["episodes"].add((int(episode.season_index), int(episode.index)))
        matched_by_folder: Dict[Tuple[str, str], List[Any]] = {}
        for card in self._get_local_cards(destination):
            folder = (str(card.get("media_key") or ""), str(card.get("folder_name") or ""))
            if folder not in matched_by_folder:
                matched_by_folder[folder] = self._card_shows(card, index, None)[0]
            for show in matched_by_folder[folder]:
                row = rows.get(f"{getattr(show.client, 'server_id', '') or ''}:{show.item_id}")
                if row is not None:
                    row["carded"].add((int(card["season_number"]), int(card["episode_number"])))
        return list(rows.values())

    def _card_needs_reupload(self, show: MediaServerItem, episode: MediaServerItem, file_path: str, *, persist: bool = True) -> bool:
        """Like a poster, a cached card still goes up again when its badge changed or the server
        no longer shows ours."""
        hook = self.overlays
        if hook is not None and self._badge_stale(episode, file_path, parent=show):
            return True
        return self._server_card_changed(episode, file_path, show, persist=persist)

    def _server_card_changed(self, episode: MediaServerItem, file_path: str, show: MediaServerItem, *, persist: bool = True) -> bool:
        """The poster check (`_server_poster_changed`) for an episode's card. Jellyfin and Tofa
        are the same code. Plex has the same rule (any upload stands, the server's own image or none is
        a loss) but answers from the ledger: the listing's hint as last recorded means nothing
        moved, so Plex is asked which image it shows only when the hint moved. Episodes are too
        many for the per-item lock fetch posters use."""
        if episode.client is None:
            return False
        hook = self.overlays
        if hook is not None and hook.tracks(getattr(episode.client, "instance_name", None), episode.item_id):
            return False  # a badged card is the overlay engine's to check
        if isinstance(getattr(episode, "native", None), dict):
            return self._server_poster_changed(episode, file_path, show, persist=persist)
        key = self._server_item_key(episode)
        entry = self._server_posters_map().get(key)
        hint = poster_key(episode)
        if entry is not None and hint == str(entry.get("hint") or ""):
            return False
        try:
            shown = self._plex_shows_an_upload(episode)
        except Exception as e:
            log_debug(LogTags.UPLOADER, f"Server card check failed for {show.title} {episode.title}: {e}", file=file_path)
            return False
        if shown is None:
            return False
        if not shown:
            if self._first_time_said("lost", episode, file_path):
                log_info(LogTags.UPLOADER, f"{show.title} {card_key(episode.season_index or 0, episode.index or 0)}: "
                                           f"the card on {self._item_server_label(episode)} is no longer ours — uploading again", file=file_path)
            return True
        if persist:
            self._save_server_poster(key, hint=hint, sha1=(entry or {}).get("sha1"), file_path=file_path)
        return False

    def _is_card_cached_for_targets(self, asset: Dict[str, Any], *, index: Dict[str, Dict[str, List[Any]]],
                                    arr_availability: Optional[Dict[str, Any]]) -> bool:
        """The skip rule of `_upload_card_asset`, asked ahead of a job."""
        shows, _why = self._card_shows(asset, index, arr_availability)
        if not shows:
            return False
        file_path = str(asset.get("path") or "")
        record = self._get_uploaded_record(file_path)
        uploaded_to_libraries = set(record.get("uploaded_to_libraries", []))
        uploaded_to_library_keys = set(record.get("uploaded_to_library_keys", []))
        uploaded_rating_keys = set(record.get("uploaded_to_rating_keys", []))
        for show in shows:
            episode = self._episodes_of(show).get((int(asset["season_number"]), int(asset["episode_number"])))
            if episode is None:
                continue
            rating_key = self._item_rating_key(episode)
            if rating_key not in uploaded_rating_keys or not self._is_item_cached_for_library(
                library_name=self._item_library_name(show), library_key=self._item_library_key(show),
                uploaded_to_libraries=uploaded_to_libraries, uploaded_to_library_keys=uploaded_to_library_keys,
            ) or self._card_needs_reupload(show, episode, file_path, persist=False):
                return False
        return True

    def _upload_card_asset(
        self,
        asset: Dict[str, Any],
        index: Dict[str, Dict[str, List[Any]]],
        dry_run: bool,
        arr_availability: Optional[Dict[str, Any]] = None,
    ) -> AssetOutcome:
        """Upload one episode card to its episode on every show the card's folder matches. A card
        is checked like a poster: it goes again when its file or its badge changed, or the
        server no longer shows ours."""
        file_path = asset["path"]
        media_key = asset["media_key"]
        asset_label = self._asset_label(asset)
        number = (int(asset["season_number"]), int(asset["episode_number"]))
        shows, why = self._card_shows(asset, index, arr_availability)
        if not shows:
            if media_key not in self._logged_missing_card_keys:
                self._logged_missing_card_keys.add(media_key)
                cause = UNMATCHED_REASON_LABELS.get(str(why), str(why))
                log_debug(LogTags.UPLOADER, f"Episode cards for '{asset.get('display_name') or media_key}' can't be applied: {cause}", file=file_path)
            return AssetOutcome(0, False, 0, {}, skip_reason=why)

        record = self._get_uploaded_record(file_path)
        uploaded_to_libraries = set(record.get("uploaded_to_libraries", []))
        uploaded_to_library_keys = set(record.get("uploaded_to_library_keys", []))
        uploaded_rating_keys = set(record.get("uploaded_to_rating_keys", []))

        uploaded = 0
        cached_skips = 0
        for show in shows:
            episode = self._episodes_of(show).get(number)
            if episode is None:
                continue
            target = f"{show.title} {card_key(*number)} → {self._item_target_label(show)}"
            library_name = self._item_library_name(show)
            library_key = self._item_library_key(show)
            rating_key = self._item_rating_key(episode)
            if rating_key in uploaded_rating_keys and self._is_item_cached_for_library(
                library_name=library_name, library_key=library_key,
                uploaded_to_libraries=uploaded_to_libraries, uploaded_to_library_keys=uploaded_to_library_keys,
            ) and not self._card_needs_reupload(show, episode, file_path, persist=not dry_run):
                cached_skips += 1
                self._tally_target(show, "artwork", "current")
                log_debug(LogTags.UPLOADER, f"Skipping cached card for {target}", file=file_path)
                continue
            if dry_run:
                log_info(LogTags.UPLOADER, f"Dry run: Uploaded card for {target}", file=file_path, asset=asset_label)
                self._tally_target(show, "artwork", "uploaded")
                uploaded += 1
                continue
            with self._upload_ready(file_path) as up_path:
                self._client_upload(episode, IMAGE_KIND_POSTER, up_path, source=file_path, parent=show)
            self._drop_file_cache(file_path)
            self._pause(self.upload_delay_ms / 2000.0)
            self._tally_target(show, "artwork", "uploaded")
            uploaded += 1
            if library_name:
                uploaded_to_libraries.add(library_name)
            if library_key:
                uploaded_to_library_keys.add(library_key)
            if rating_key:
                uploaded_rating_keys.add(rating_key)
            self._mark_uploaded(file_path, library_name=library_name, library_key=library_key, media_type="episodes", rating_key=rating_key)
            log_info(LogTags.UPLOADER, f"Uploaded card for {target}", file=file_path, asset=asset_label)
        if uploaded == 0 and cached_skips == 0:
            if media_key not in self._logged_missing_episode_keys:
                self._logged_missing_episode_keys.add(media_key)
                labels = ", ".join(self._library_labels_for_items(shows)) or "the server"
                log_debug(LogTags.UPLOADER, f"{asset_label} and maybe more of its show's cards wait: {labels} has no such episode yet", file=file_path)
            return AssetOutcome(0, True, len(shows), {}, seasons_missing=1, waiting=self._waiting_entry(shows, card_key(*number)))
        return AssetOutcome(uploaded, True, len(shows), {})

    def _log_artwork_summary(self, stats: Dict[str, Any], *, dry_run: bool) -> None:
        """The artwork outcome block of a single-item pass. A webhook job's retries log it again
        only when it changed; with nothing matched while a server is still awaited it goes to DEBUG."""
        lines = artwork_summary_lines(stats["artwork"], dry_run=dry_run, final=False)
        if lines == self._said_artwork_summary:
            return
        self._said_artwork_summary = lines
        artwork = stats["artwork"]
        matched_any = int(artwork.get("uploaded_files", 0) or 0) or int(artwork.get("already_current", 0) or 0)
        log = log_info if matched_any or not self._targeted_pending_servers else log_debug
        for line in lines:
            log(LogTags.UPLOADER, line)

    def _process_artwork_for_upload(
        self,
        *,
        artwork_assets: List[Dict[str, Any]],
        index: Dict[str, Dict[str, List[Any]]],
        stats: Dict[str, Any],
        dry_run: bool,
        arr_availability: Optional[Dict[str, Any]] = None,
        progress_callback: Optional[AssetUploadProgressCallback] = None,
        at_once: bool = False,
    ) -> None:
        art = stats["artwork"]
        total = len(artwork_assets)
        done = 0

        def handle(asset: Dict[str, Any]) -> None:
            nonlocal done
            try:
                with self._one_shrunk_copy(str(asset.get("path") or "")):
                    outcome = self._upload_artwork_asset(asset, index, dry_run, arr_availability=arr_availability)
                uploaded_count = outcome.uploaded
                if outcome.matched:
                    art["matched"] += 1
                    art["uploaded_files" if uploaded_count > 0 else "awaiting_plex" if outcome.seasons_missing else "already_current"] += 1
                    if uploaded_count == 0 and outcome.seasons_missing:
                        self._note_waiting(art, outcome)
                elif outcome.skip_reason in art["unmatched_reasons"]:
                    art["unmatched_reasons"][outcome.skip_reason] += 1
                if dry_run:
                    art["would_upload"] += uploaded_count
                else:
                    art["uploaded"] += uploaded_count
                if uploaded_count == 0:
                    art["skipped"] += 1
                else:
                    atype = str(asset.get("artwork_type") or "")
                    if atype in art["by_type"]:
                        art["by_type"][atype] += 1  # files, like the uploaded line it sits under
            except Exception as e:
                if isinstance(e, SQLAlchemyError):
                    self.db.rollback()
                art["errors"] += 1
                log_error(LogTags.UPLOADER, f"Failed processing artwork '{asset.get('path')}': {e}\n{traceback.format_exc()}")
            done += 1
            if progress_callback:
                try:
                    file_name = Path(str(asset.get("path") or "")).name
                    label = "would upload" if dry_run else "uploaded"
                    value = art["would_upload"] if dry_run else art["uploaded"]
                    progress_callback(
                        done, total,
                        {"matched": art["matched"], "uploaded": art["uploaded"], "would_upload": art["would_upload"], "skipped": art["skipped"], "errors": art["errors"]},
                        f"Artwork {done}/{total}: {file_name} | {label}={value}, "
                        f"already current={art['already_current']}, errors={art['errors']}",
                    )
                except Exception as callback_error:
                    log_warning(LogTags.UPLOADER, f"Artwork upload progress callback failed: {callback_error}")

        # A title's artwork files stay with one worker: they reach the server one at a time.
        self._each_asset(artwork_assets, handle, at_once=at_once and not dry_run, together=lambda asset: asset.get("media_key"))

    def _note_year_discrepancy(
        self,
        asset: Dict[str, Any],
        matched_items: List[Any],
        asset_id_keys: List[Any],
        file_path: str,
    ) -> None:
        """Record (and warn) when a poster was matched to a Plex item by unique ID but the
        on-disk asset folder's year disagrees with the server item's year.

        The upload is correct — the ID is authoritative — but the year mismatch signals
        stale metadata on one side that the user may want to reconcile."""
        folder_year = asset.get("folder_year")
        if folder_year is None or not asset_id_keys:
            return

        for item in matched_items:
            plex_year = getattr(item, "year", None)
            if not isinstance(plex_year, int) or plex_year == folder_year:
                continue

            title = str(asset.get("display_name") or asset.get("media_key") or "Unknown")
            descriptor = {
                "title": title,
                "folder_year": int(folder_year),
                "plex_year": int(plex_year),
            }
            if descriptor not in self._year_discrepancies:
                self._year_discrepancies.append(descriptor)

            log_warning(
                LogTags.UPLOADER,
                f"Year discrepancy: matched '{title}' by ID and uploaded, but server year "
                f"{plex_year} differs from the asset folder's year {folder_year}",
                file=file_path,
                title=title,
                plex_year=plex_year,
                folder_year=folder_year,
            )
            return

    def _seasons_for_show(self, show: MediaServerItem) -> List[MediaServerItem]:
        """Season list for a show, cached per run. In a full run the first show of a library
        lists every season of that library in one request and fills the cache for all its
        shows; a single title, or a show the listing did not cover, asks for its own seasons."""
        server_id = str(getattr(show.client, "server_id", "") or "")
        key = f"{server_id}:{show.item_id}"
        cached = self._season_list_cache.get(key)
        if cached is not None:
            return cached
        library_key = str(show.library_key or "")
        lib_token = f"{server_id}:{library_key}"
        if library_key and not self._single_target and lib_token not in self._season_libraries_loaded:
            self._season_libraries_loaded.add(lib_token)
            try:
                by_show: Dict[str, List[MediaServerItem]] = {}
                library_seasons = show.client.get_library_seasons(library_key)
                self._register_for_locks(show.client, library_key, "season", library_seasons)
                for season in library_seasons:
                    if season.parent_id:
                        by_show.setdefault(f"{server_id}:{season.parent_id}", []).append(season)
                for show_key, seasons in by_show.items():
                    self._season_list_cache.setdefault(show_key, sorted(seasons, key=lambda s: (s.index is None, s.index or 0)))
            except Exception as e:
                log_debug(LogTags.UPLOADER, f"Season listing for library {library_key} failed, falling back to per-show lookups: {e}")
            cached = self._season_list_cache.get(key)
            if cached is not None:
                return cached
        cached = show.client.get_seasons(show)
        self._season_list_cache[key] = cached
        self._register_for_locks(show.client, f"{library_key}/{show.item_id}", "season", cached, replace=True)
        return cached

    def _tally_target(self, item: MediaServerItem, kind: str, outcome: str) -> None:
        """Count one server's share of the run: `kind` is posters or artwork, `outcome` uploaded
        (a dry run's would-upload too) or current (already there)."""
        client = getattr(item, "client", None)
        name = str(getattr(client, "instance_name", "") or "") if client is not None else ""
        if not name:
            return
        row = self._by_instance.setdefault(name, {"type": str(getattr(client, "server_type", "") or ""),
                                                  "posters_uploaded": 0, "posters_current": 0, "artwork_uploaded": 0, "artwork_current": 0})
        row[f"{kind}_{outcome}"] += 1

    def _item_server_label(self, item: MediaServerItem) -> str:
        """'Plex' / 'Jellyfin', with the instance name when it adds information."""
        client = item.client
        if client is None:
            return ""
        return server_label(
            str(getattr(client, "server_type", "") or ""),
            str(getattr(client, "instance_name", "") or ""),
        )

    def _waiting_entry(self, shows: List[Any], part: str) -> Dict[str, str]:
        # The show, the season or episode the server lacks, and the libraries it was looked for in.
        show = shows[0]
        return {
            "show": f"{show.title} ({show.year})" if show.year else str(show.title),
            "part": part,
            "where": ", ".join(sorted({self._item_target_label(item) for item in shows})),
        }

    @staticmethod
    def _note_waiting(stats: Dict[str, Any], outcome: AssetOutcome) -> None:
        if outcome.waiting and len(stats["awaiting_items"]) < AWAITING_LISTED:
            stats["awaiting_items"].append(outcome.waiting)

    def _item_target_label(self, item: MediaServerItem) -> str:
        """Where an upload lands: "Plex 'name' / Movies" (server, then library when known)."""
        server = self._item_server_label(item) or "media server"
        library = self._item_library_name(item)
        return f"{server} / {library}" if library else server

    def _item_supports_image_kind(self, item: MediaServerItem, kind: str) -> bool:
        """Squareart is capability-gated (no Jellyfin or Tofa image type for it); for the rest
        the server says which of its items take the kind (a Tofa collection has no logo)."""
        client = item.client
        if client is None:
            return True
        if kind == IMAGE_KIND_SQUAREART:
            return bool(client.supports(CAP_SQUAREART))
        takes = getattr(client, "takes_image", None)
        return bool(takes(item, kind)) if callable(takes) else True

    def _run_client(self, instance: Dict[str, Any]) -> Optional[MediaServerClient]:
        """The client this job already read a server with, so the overlay engine lists from the
        same read instead of asking the server for everything again. A server the index did not
        read gets one client for the job."""
        name = str(instance.get("name") or "")
        client = self._run_clients.get(name)
        if client is None:
            client = create_media_server_client(instance)
            if client is not None:
                self._run_clients[name] = client
        return client

    @property
    def overlays(self) -> Any:
        """The overlay engine for this run: posters get their badge composed before the upload,
        so the server receives one file. None while overlays are off and nothing is badged."""
        if self._overlay_hook is _UNSET:
            try:
                from services.overlays.server import build_server_engine

                self._overlay_hook = build_server_engine(self.db, client_factory=self._run_client)
                if self._overlay_hook is not None:
                    self._overlay_hook.off_turn = self._off_turn
            except Exception as e:
                log_warning(LogTags.UPLOADER, f"Overlays are unavailable for this run: {e}")
                self._overlay_hook = None
        return self._overlay_hook

    PROGRESS_STEPS = 1000  # how finely a full run tells the job where it is

    @classmethod
    def _part_progress(cls, callback: Optional[AssetUploadProgressCallback], start: float, end: float) -> Optional[AssetUploadProgressCallback]:
        """A part of a full run counts its own items (posters, artwork, the badging after them).
        The job hears where that puts the whole run: the part's share of it runs from `start` to
        `end`, so the bar keeps moving through every part instead of filling up in the first."""
        if callback is None:
            return None

        def report(done: int, total: int, stats: Dict[str, int], message: str) -> None:
            share = min(max(done / max(int(total or 0), 1), 0.0), 1.0)
            callback(int((start + (end - start) * share) * cls.PROGRESS_STEPS), cls.PROGRESS_STEPS, stats, message)

        return report

    def badges_the_rest(self) -> bool:
        """Does a run, a webhook or a single upload end by badging what it has no file for (see _badge_the_rest)?"""
        hook = self.overlays
        return hook is not None and bool(hook.badges_server_images())

    def _preload_overlay_media(self, progress_callback: Optional[AssetUploadProgressCallback] = None) -> None:
        """A full run that ends by badging the rest lists each library's media files for that pass
        anyway. They are read once, up front, so the posters use the listing instead of asking
        the server item by item. Never fails the run."""
        hook = self.overlays
        if hook is None or not hook.badges_server_images():
            return
        if progress_callback:
            progress_callback(0, 1, {}, "Overlays: reading file details")
        try:
            hook.preload_media()
        except Exception as e:
            log_warning(LogTags.UPLOADER, f"Could not read the media details up front, so each item is asked for its own: {e}")

    def _badge_the_rest(self, *, dry_run: bool, progress_callback: Optional[AssetUploadProgressCallback] = None) -> None:
        """The end of a full run: what it had no file to send for. With those options on, an item
        with no Posterflow poster and an episode with no Posterflow card get their badge on the
        image the server already has. Never fails the run."""
        hook = self.overlays
        if not self.badges_the_rest():
            return

        def progress(_phase: str, current: int, total: int, message: str) -> None:
            if progress_callback:
                progress_callback(current, total, {}, message)

        try:
            hook.run(mode="incremental", dry_run=dry_run, progress=progress, rest_only=True)
        except Exception as e:
            log_warning(LogTags.UPLOADER, f"Could not badge the items without a Posterflow poster or card: {e}")

    def badge_target_server_images(self, *, media_type: str, title: str, year: Optional[int] = None, season_number: Optional[int] = None,
                                   tmdb_id: Optional[int] = None, tvdb_id: Optional[int] = None, imdb_id: Optional[str] = None,
                                   imported_episodes: Iterable[Tuple[int, int]] = (), episodes_only: bool = False,
                                   dry_run: bool = False) -> Dict[str, Any]:
        """A webhook's or a single upload's title, once its files are sent: what it has no file
        for gets its badge on the image the server has (as _badge_the_rest gives a full run),
        wherever the last search found the title. That is the movie's or the show's poster, the
        season's poster (every season's when none is named), and those seasons' episodes that
        carry no badge yet or were just imported.
        episodes_only: the imported episodes alone, no poster and no other episode.
        dry_run: nothing is sent; the counts are what would be badged.
        Returns the posters and cards badged, the items that failed and, under `waiting`, the
        imported episodes a server has not scanned in: {'S02E05': ["Jellyfin 'main'"]}."""
        outcome: Dict[str, Any] = {"posters": 0, "cards": 0, "failed": 0, "waiting": {}}
        context = self._preflight_context_cache  # the job's last search: an index is never built for this
        index = context[2] if context else None
        if not index or not self.badges_the_rest():
            return outcome
        hook = self.overlays
        movie = str(media_type or "").lower().strip() == "movie"
        id_keys = sorted(self._target_asset_id_keys(tmdb_id=tmdb_id, tvdb_id=tvdb_id, imdb_id=imdb_id))
        bucket = index["movies" if movie else "shows"]
        found = self._dedupe_plex_items([item for key in sorted(self._candidate_media_keys(title, year))
                                         for item in self._resolve_index_candidates(bucket, key, id_keys, year)])
        if movie and self._expected_edition is not None:
            # An edition upgrade sent its files to that edition's copy. The title's other copies are
            # left as they are: the one Plex is about to drop, or another edition that is kept.
            matching, _other_editions, other_items = self._edition_split(found)
            found = matching + other_items
        items: List[Tuple[MediaServerItem, Optional[MediaServerItem]]] = [] if episodes_only else [(item, None) for item in found]
        if not movie:
            self._single_target = True
            self._season_list_cache.clear()
            self._episode_list_cache.clear()
            wanted = {(int(season), int(number)) for season, number in imported_episodes}
            listed: Dict[str, Set[Tuple[int, int]]] = {}  # per server: the episodes any of its copies of the show lists
            for show in found:
                if hook.badges_seasons() and not episodes_only:
                    items += [(season, show) for season in self._seasons_for_show(show) if season_number is None or season.index == season_number]
                if not hook.wants_server_cards(show):
                    continue
                episodes = self._episodes_of(show)
                listed.setdefault(self._item_server_label(show) or "media server", set()).update(episodes)
                instance_name = getattr(show.client, "instance_name", None)
                items += [(episode, show) for number, episode in sorted(episodes.items())
                          if (season_number is None or number[0] == season_number)
                          and (number in wanted or not (episodes_only or hook.tracks(instance_name, episode.item_id)))]
            for number in sorted(wanted):
                missing = sorted(server for server, has in listed.items() if number not in has)
                if missing:
                    outcome["waiting"][card_key(*number)] = missing
        outcome.update(hook.badge_on_server(items, dry_run=dry_run))
        return outcome

    def finish_overlays(self) -> None:
        """At the end of a job: keep what the overlay engine learned (TMDB records, badge state)
        and log its summary. Nothing to do when no poster went through it."""
        hook = self._overlay_hook
        if hook is _UNSET or hook is None:
            return
        try:
            hook.flush()
            hook.log_summary()
        except Exception as e:
            log_warning(LogTags.UPLOADER, f"Could not save what the overlay engine learned this run: {e}")

    def _client_upload(self, item: MediaServerItem, kind: str, filepath: str, *, source: Optional[str] = None,
                       parent: Optional[MediaServerItem] = None) -> None:
        """Push an image via the item's owning media server client; transport errors propagate.
        A poster goes through the overlay engine first, which may hand back a badged copy."""
        client = item.client
        if client is None:
            raise RuntimeError(f"{kind} upload not supported for this media server item")
        claim = self._claim(item, parent)
        try:
            hook = self.overlays if kind == IMAGE_KIND_POSTER else None
            upload_path = filepath
            if hook is not None:
                composite = hook.compose_for_upload(client.instance_name, item, filepath, source_path=source or filepath, parent=parent)
                if composite:
                    upload_path = composite
            sent_sha1 = None
            ok = False
            try:
                with self._off_turn():
                    sent_sha1 = self._sha1_of_file(upload_path) if kind == IMAGE_KIND_POSTER else None  # before the engine discards a composite
                    ok = bool(client.upload_image(item, kind, upload_path))
            finally:
                if hook is not None:
                    hook.record_upload(client.instance_name, item, ok, parent=parent)
            if not ok:
                raise RuntimeError(f"{kind} upload not supported for this media server item")
            if kind == IMAGE_KIND_POSTER:
                self._record_server_poster_after_upload(item, sent_sha1, source or filepath)
        finally:
            self._release(claim)

    def _badge_stale(self, item: Optional[MediaServerItem], file_path: str, parent: Optional[MediaServerItem] = None) -> bool:
        """A cached poster whose overlay badge changed since (status moved on, settings edited,
        overlays switched off) goes up again, badged or plain as the engine decides."""
        hook = self.overlays
        if hook is None or item is None or item.client is None:
            return False
        try:
            stale = bool(hook.badge_stale(item.client.instance_name, item, file_path, parent=parent))
        except Exception as e:
            log_debug(LogTags.UPLOADER, f"Overlay check failed: {e}", file=file_path)
            return False
        if stale and self._first_time_said("badge", item, file_path):
            log_debug(LogTags.UPLOADER, f"Overlay badge changed for {item.title}: re-uploading", file=file_path)
        return stale

    def _first_time_said(self, reason: str, item: MediaServerItem, file_path: str) -> bool:
        """True the first time a job gives this reason for an item's file; its later checks ask again."""
        key = f"{reason}|{self._server_item_key(item)}|{file_path}"
        if key in self._said_reupload:
            return False
        self._said_reupload.add(key)
        return True

    # ── is our poster still the one on the server? ─────────────────────────
    def _poster_needs_reupload(self, item: MediaServerItem, file_path: str, parent: Optional[MediaServerItem] = None, *, persist: bool = True) -> bool:
        """A cached poster still goes up again when its badge changed or the server no longer
        shows ours."""
        return self._badge_stale(item, file_path, parent) or self._server_poster_changed(item, file_path, parent, persist=persist)

    def _season_poster_needs_reupload(self, show: MediaServerItem, season_obj: Optional[MediaServerItem], file_path: str, *, persist: bool = True) -> bool:
        if season_obj is None:
            return False
        hook = self.overlays
        if hook is not None and hook.badges_seasons() and self._badge_stale(season_obj, file_path, parent=show):
            return True
        return self._server_poster_changed(season_obj, file_path, show, persist=persist)

    @staticmethod
    def _server_item_key(item: MediaServerItem) -> str:
        client = item.client
        instance = str(getattr(client, "instance_name", None) or getattr(client, "server_id", None) or "?")
        return server_poster_key(instance, str(item.item_id))

    def _server_posters_map(self) -> Dict[str, Dict[str, Any]]:
        if self._server_posters is None:
            self._server_posters = load_server_posters(self.db)
        return self._server_posters

    def _save_server_poster(self, key: str, *, hint: str, sha1: Optional[str], file_path: str) -> None:
        instance, item_id = key.split("|", 1)
        self._server_posters_map()[key] = upsert_server_poster(self.db, instance, item_id, hint=hint, sha1=sha1, file_path=file_path, commit=False)
        self._count_pending_write()

    def _count_pending_write(self) -> None:
        """A small write (a ledger row, a bundle note) waits for its commit with the others."""
        self._server_posters_pending += 1
        if self._server_posters_pending >= 100:  # short transactions: SQLite has one writer
            self.commit_server_posters()

    @staticmethod
    def _sha1_of_file(path: str) -> Optional[str]:
        try:
            with open(path, "rb") as f:
                return hashlib.sha1(f.read()).hexdigest()  # nosec B324 — Plex's own naming of uploads
        except OSError:
            return None

    def _record_server_poster_after_upload(self, item: MediaServerItem, sent_sha1: Optional[str], file_path: str) -> None:
        """Remember what we just sent to Jellyfin or Tofa: its image tag, fetched now, is what
        the listing shows later. Plex needs no row: its listing says whether the poster field is
        locked, and a lookup settles the rest."""
        client = item.client
        if getattr(client, "server_type", "") not in TAGGED_IMAGE_SERVERS:
            return
        try:
            with self._off_turn():
                fresh = client.get_item(item.item_id)
            hint = poster_key(fresh) if fresh is not None else ""
        except Exception:
            hint = ""
        try:
            self._save_server_poster(self._server_item_key(item), hint=hint, sha1=sent_sha1, file_path=file_path)
        except Exception as e:
            log_debug(LogTags.UPLOADER, f"Could not record the server poster for {item.title}: {e}", file=file_path)

    def _server_poster_changed(self, item: Optional[MediaServerItem], file_path: str, parent: Optional[MediaServerItem] = None, *, persist: bool = True) -> bool:
        """Did the poster we uploaded stop being the one the server shows? Only asked for items
        the upload cache already calls done.

        Plex, from the listing alone: a locked poster field means someone chose or uploaded the
        poster (us, Kometa, a user) and it stands; unlocked or unknown costs one posters lookup,
        where any upload stands and a provider image or no poster is a loss. No ledger involved.

        Jellyfin, from the ledger: the listing's image tag is the image itself, so a tag other
        than the one recorded after our upload is a replacement, and no primary image at all is
        a loss. An item without a row (uploaded before the ledger) is checked once by the stored
        image's size against the placed file, since Jellyfin keeps uploads byte for byte, and
        recorded. Nothing is assumed ours."""
        if item is None or item.client is None:
            return False
        hook = self.overlays
        if hook is not None and hook.tracks(getattr(item.client, "instance_name", None), item.item_id):
            return False  # a badged poster is the overlay engine's to check
        label = f"{parent.title} {item.title}" if parent is not None else str(item.title)
        hint: Optional[str] = None
        sha1: Optional[str] = None
        try:
            if not isinstance(getattr(item, "native", None), dict):
                changed = bool(self._plex_poster_lost(item))
            else:
                key = self._server_item_key(item)
                entry = self._server_posters_map().get(key)
                hint = poster_key(item)
                sha1 = entry.get("sha1") if entry else None
                if not hint:
                    changed = True  # Jellyfin lists no primary image, yet we uploaded one here
                elif entry is None:
                    ours = self._jellyfin_poster_is_ours_unrecorded(item, file_path)
                    if ours is None:
                        return False  # the server could not tell us: leave the item alone, record nothing
                    changed = not ours
                    sha1 = self._sha1_of_file(file_path)
                else:
                    if hint == str(entry.get("hint") or ""):
                        return False
                    changed = bool(entry.get("hint"))  # a known tag moved; none known = first look after our upload
        except Exception as e:
            log_debug(LogTags.UPLOADER, f"Server poster check failed for {label}: {e}", file=file_path)
            return False
        if changed:
            if isinstance(getattr(item, "native", None), dict):
                self._server_lost_items.add(self._server_item_key(item))
            if self._first_time_said("lost", item, file_path):
                log_info(LogTags.UPLOADER, f"{label}: the poster on {self._item_server_label(item)} is no longer ours — uploading again", file=file_path)
            return True
        if persist and hint is not None:
            self._save_server_poster(self._server_item_key(item), hint=hint, sha1=sha1, file_path=file_path)
        return False

    def _server_lost(self, item: MediaServerItem) -> bool:
        """Jellyfin and Tofa: did this run find the item's poster no longer ours? Then the server
        most likely shows its own images again, artwork included."""
        if not isinstance(getattr(item, "native", None), dict):
            return False
        key = self._server_item_key(item)
        hook = None if self._overlay_hook is _UNSET else self._overlay_hook
        return key in self._server_lost_items or key in getattr(hook, "lost_on_server", ())

    def _plex_poster_lost(self, item: MediaServerItem) -> Optional[bool]:
        """Plex: True when the item shows the agent's poster (or none) instead of a chosen one.
        The poster field's lock answers without a per-item request (fetched in batches for the
        item's whole library on first use); an item without a known lock costs one posters
        lookup. None = can't say."""
        if item.thumb_locked is None:
            group = self._lock_group_of.get(f"{getattr(item.client, 'server_id', '') or ''}:{item.item_id}")
            if group and group not in self._lock_groups_fetched:
                self._lock_groups_fetched.add(group)
                try:
                    item.client.fill_thumb_locks(self._lock_groups.get(group, []))
                except Exception as e:
                    log_debug(LogTags.UPLOADER, f"Plex lock fetch failed for {group}: {e}")
        if item.thumb_locked:
            return False
        present = self._plex_shows_an_upload(item)
        return None if present is None else not present

    def _jellyfin_poster_is_ours_unrecorded(self, item: MediaServerItem, file_path: str) -> Optional[bool]:
        """Jellyfin item without a ledger row: is the stored image the placed file, by size?"""
        size = item.client.poster_image_size(item)
        if size is None:
            return None
        try:
            return int(size) == os.path.getsize(file_path)
        except (OSError, TypeError, ValueError):
            return None

    @staticmethod
    def _plex_shows_an_upload(item: MediaServerItem) -> Optional[bool]:
        """Does Plex show an uploaded poster on the item at all? Ours, Kometa's overlay composite
        drawn over ours, a Kometa asset or mass-poster upload, a user's own upload: all stand, so
        Posterflow never fights another uploader. A provider image, or no poster, is a cleared or
        reset item and the only case that gets our poster back. None when Plex cannot say."""
        selected = stable_poster_key(item)
        if not selected:
            return None
        return bool(upload_sha(selected))

    def _remove_overlay_label_if_present(self, item: MediaServerItem, *, file_path: str) -> None:
        client = item.client
        if client is None:
            return
        try:
            client.remove_label(item, "Overlay")
        except Exception as e:
            log_warning(
                LogTags.UPLOADER,
                f"Failed to remove Overlay label after upload: {e}",
                file=file_path,
            )

    def _infer_media_type_filter_from_asset(self, asset: Dict[str, Any]) -> Optional[str]:
        file_path = str(asset.get("path", "")).lower()

        # {tvdb-} is a reliable unique signal for TV series.
        # {imdb-} and {tmdb-} are intentionally NOT used here — both movies and
        # TV shows share these IDs, so inferring "movie" from them causes show
        # posters in imdb-keyed folders to be silently skipped (no movie match
        # found in Plex for what is actually a series). Let the Plex index
        # resolution in _resolve_target_media_type handle ambiguous cases.
        if "{tvdb-" in file_path:
            return "show"
        if asset.get("series_folder"):
            return "show"

        return None

    def _infer_media_type_filter_from_arr(
        self,
        asset: Dict[str, Any],
        arr_availability: Optional[Dict[str, Any]],
    ) -> Optional[str]:
        if not arr_availability:
            return None

        media_key = str(asset.get("media_key", "")).strip()
        if not media_key:
            return None

        asset_id_keys = self._extract_asset_id_keys(asset)
        movies_index = arr_availability.get("movies", {})
        shows_index = arr_availability.get("shows", {})

        # Check by ID keys first — these are unambiguous
        for id_key in asset_id_keys:
            in_movies_by_id = id_key in movies_index
            in_shows_by_id = id_key in shows_index
            if in_movies_by_id and not in_shows_by_id:
                return "movie"
            if in_shows_by_id and not in_movies_by_id:
                return "show"
            if in_movies_by_id and in_shows_by_id:
                # Same ID in both — genuinely ambiguous even with IDs
                return "ambiguous"

        # Fall back to title-based lookup
        in_movies = media_key in movies_index
        in_shows = media_key in shows_index

        if in_movies and in_shows:
            return "ambiguous"
        if in_movies:
            return "movie"
        if in_shows:
            return "show"
        return None

    def _resolve_movie_show_filter(
        self,
        asset: Dict[str, Any],
        arr_availability: Optional[Dict[str, Any]],
        *,
        has_movies: bool,
        has_shows: bool,
        owner: Optional[str] = None,
    ) -> Tuple[Optional[str], Optional[str]]:
        """Disambiguate a movie-vs-series asset via the ARR title index, falling
        back to which Plex sections produced matches.

        When ARR reports the title in both catalogs ("ambiguous"), a Plex section
        that found it unambiguously is trusted over the title-based ARR collision;
        otherwise the collision is reported to the caller.
        """
        if owner:
            return owner, None
        arr_inferred_filter = self._infer_media_type_filter_from_arr(asset, arr_availability)
        if arr_inferred_filter == "ambiguous":
            if has_movies and not has_shows:
                return "movie", None
            if has_shows and not has_movies:
                return "show", None
            return None, "ARR matched both movie and series"
        if arr_inferred_filter:
            return arr_inferred_filter, None
        if has_movies and has_shows:
            return None, "matched in both movie and show sections"
        if has_movies:
            return "movie", None
        if has_shows:
            return "show", None
        return None, None

    def _resolve_target_media_type(
        self,
        asset: Dict[str, Any],
        *,
        media_type_filter: Optional[str],
        arr_availability: Optional[Dict[str, Any]],
        movies_raw: List[Any],
        shows_raw: List[Any],
        collections_raw: List[Any],
    ) -> Tuple[Optional[str], Optional[str]]:
        if media_type_filter in {"show", "collection"}:
            if media_type_filter == "show" and self._folder_owner(asset, movies_raw, shows_raw) == "movie":
                return None, self.REASON_OTHER_ITEMS_FOLDER
            if media_type_filter != "collection" and self._dedupe_plex_items(collections_raw):
                return "collection", None
            return media_type_filter, None

        if media_type_filter == "movie":
            # Explicit movie filter: honour it directly.  Don't redirect to a
            # collection even when one with the same normalized title exists.
            if self._is_series_asset(asset) or self._folder_owner(asset, movies_raw, shows_raw) == "show":
                return None, self.REASON_OTHER_ITEMS_FOLDER
            return "movie", None

        explicit_filter = self._infer_media_type_filter_from_asset(asset)
        if explicit_filter:
            return explicit_filter, None

        if str(asset.get("asset_type", "")).lower() == "season":
            return "show", None

        has_movies = bool(self._dedupe_plex_items(movies_raw))
        has_shows = bool(self._dedupe_plex_items(shows_raw))
        has_collections = bool(self._dedupe_plex_items(collections_raw))
        owner = self._folder_owner(asset, movies_raw, shows_raw) if has_movies and has_shows else None

        # Folders that carry a year follow the movie/show naming convention
        # (e.g. "300 (2007) {tmdb-1271}").  Resolve against movies/shows first
        # so a movie poster is not accidentally uploaded to a same-named
        # collection (e.g. "300 Collection") just because both share the
        # normalized media_key "300".
        if asset.get("folder_year") is not None:
            return self._resolve_movie_show_filter(
                asset, arr_availability, has_movies=has_movies, has_shows=has_shows, owner=owner
            )

        # No folder year → collection-style asset; prefer collections when available.
        if has_collections:
            return "collection", None
        if asset.get("shadowed_by_year"):
            return None, self.REASON_COLLECTION_SHADOWED

        return self._resolve_movie_show_filter(
            asset, arr_availability, has_movies=has_movies, has_shows=has_shows, owner=owner
        )

    @staticmethod
    def _candidate_groups_for_filter(
        inferred_filter: Optional[str],
        movies_raw: List[Any],
        shows_raw: List[Any],
        collections_raw: List[Any],
    ) -> List[List[Any]]:
        """Order the raw candidate lists to try for a resolved media-type filter.

        Movies/series map to their own section; everything else (collections and
        any unrecognized filter) falls back to the collections candidates.
        """
        if inferred_filter == "movie":
            return [movies_raw]
        if inferred_filter == "show":
            return [shows_raw]
        return [collections_raw]

    def _extract_asset_id_keys(self, asset: Dict[str, Any]) -> List[str]:
        path = str(asset.get("path", ""))
        if not path:
            return []
        matches = POSTER_ID_PATTERN.findall(path)
        id_keys = []
        for source, value in matches:
            normalized_source = str(source).strip().lower()
            normalized_value = str(value).strip().lower()
            if normalized_source and normalized_value:
                id_keys.append(f"id:{normalized_source}:{normalized_value}")
        return sorted(set(id_keys))

    def _extract_plex_id_keys(self, item: MediaServerItem) -> List[str]:
        id_keys: set[str] = set()
        for source, value in (item.provider_ids or {}).items():
            if source in ID_PROVIDERS and value:
                id_keys.add(f"id:{source}:{value}")
        return sorted(id_keys)

    @staticmethod
    def _arr_title_of_folder(titles: Dict[str, Any], asset: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """What the Arr holds for a placed folder. A folder with a year is the title of that year,
        or the one a year off when the Arr has just one such; never a same-named title further away
        (a remake the Arr does not hold). A folder with no year is looked up by name."""
        media_key = str(asset.get("media_key", "")).strip()
        if not media_key:
            return None
        folder_year = asset.get("folder_year")
        if folder_year is None:
            record = titles.get(media_key)
            return record if isinstance(record, dict) else None
        record = titles.get(f"{media_key}::{folder_year}")
        if isinstance(record, dict):
            return record
        a_year_off = [titles.get(f"{media_key}::{folder_year + step}") for step in (-1, 1)]
        found = [entry for entry in a_year_off if isinstance(entry, dict)]
        if len(found) == 2 and found[0] is found[1]:
            found = found[:1]
        return found[0] if len(found) == 1 else None

    def _arr_id_keys_for_asset(
        self,
        asset: Dict[str, Any],
        arr_availability: Optional[Dict[str, Any]],
        inferred_filter: Optional[str] = None,
    ) -> List[str]:
        """Return TVDB/TMDB/IMDB id keys sourced from the ARR index for an asset
        that has no embedded ID tokens in its file path.  Used to supplement
        asset_id_keys so GUID-based Plex matching works even when folder names
        don't include {tvdb-…} / {tmdb-…} tokens."""
        if not arr_availability:
            return []
        media_key = str(asset.get("media_key", "")).strip()
        if not media_key:
            return []

        id_keys: set[str] = set()
        check_shows = inferred_filter in {None, "show"}
        check_movies = inferred_filter in {None, "movie"}

        if check_shows:
            record = self._arr_title_of_folder(arr_availability.get("shows", {}), asset)
            if isinstance(record, dict):
                tvdb_id = record.get("tvdb_id")
                imdb_id = record.get("imdb_id")
                if isinstance(tvdb_id, int):
                    id_keys.add(f"id:tvdb:{tvdb_id}")
                if isinstance(imdb_id, str) and imdb_id:
                    id_keys.add(f"id:imdb:{imdb_id}")

        if check_movies:
            record = self._arr_title_of_folder(arr_availability.get("movies", {}), asset)
            if isinstance(record, dict):
                tmdb_id = record.get("tmdb_id")
                imdb_id = record.get("imdb_id")
                if isinstance(tmdb_id, int):
                    id_keys.add(f"id:tmdb:{tmdb_id}")
                if isinstance(imdb_id, str) and imdb_id:
                    id_keys.add(f"id:imdb:{imdb_id}")

        return sorted(id_keys)

    @staticmethod
    def _item_folder_names(item: Any) -> set[str]:
        """Basenames of the item's on-disk folder(s): a show's location, a movie file's parent."""
        names: set[str] = set()
        for raw in (getattr(item, "paths", None) or []):
            path = Path(str(raw))
            names.add(path.name.casefold())
            names.add(path.parent.name.casefold())
        return names

    def _folder_twins(self, plain_results: List[Any], folder_name: Optional[str]) -> List[Any]:
        """Id-less server items whose on-disk folder is named exactly like the placed folder: the
        same directory, so the same item, whatever year or ids the agent failed to attach."""
        if not folder_name:
            return []
        wanted = folder_name.casefold()
        return [
            item for item in plain_results
            if not (getattr(item, "provider_ids", None) or {}) and wanted in self._item_folder_names(item)
        ]

    def _resolve_index_candidates(
        self,
        index_map: Dict[str, List[Any]],
        media_key: str,
        asset_id_keys: List[str],
        folder_year: Optional[int] = None,
        folder_name: Optional[str] = None,
    ) -> List[Any]:
        def _item_year(item: Any) -> Optional[int]:
            try:
                return getattr(item, "year", None)
            except Exception:
                return None

        plain_results = index_map.get(media_key, [])
        # Id-less items (legacy agents, Personal Media) live only under the plain key; an exact
        # folder-name match keeps them beside the id hits instead of being skipped silently.
        twins = self._folder_twins(plain_results, folder_name)

        def _with_twins(items: List[Any]) -> List[Any]:
            return self._dedupe_plex_items(list(items) + twins) if twins else items

        if asset_id_keys:
            id_candidates: List[Any] = []
            for id_key in asset_id_keys:
                id_candidates.extend(index_map.get(id_key, []))
            deduped_id_candidates = self._dedupe_plex_items(id_candidates)
            if deduped_id_candidates:
                if folder_year is not None:
                    year_filtered = [item for item in deduped_id_candidates if _item_year(item) == folder_year]
                    if year_filtered:
                        return _with_twins(year_filtered)
                    # ID matched but folder year disagrees with Plex (e.g. folder
                    # "Michael (2025)" vs Plex year 2026). A unique ID match is
                    # authoritative — trust it over the folder year rather than
                    # discarding it and falling back to a title+year lookup.
                return _with_twins(deduped_id_candidates)
            # IDs were present but nothing matched in the Plex index. Two possible causes:
            # (a) Plex hasn't scanned the item yet — we must not fall back to a same-title
            #     different-year item (e.g. plex_1957 when we want plex_2007).
            # (b) The Plex item exists but has no external GUIDs configured — a plain
            #     title+year match is still safe and correct.
            # Try a year-filtered title-key lookup to distinguish the two cases.
            # If it finds a year-correct item, return it (case b).
            # If nothing matches the year, return only exact folder twins (or nothing, to retry).
            if folder_year is not None:
                if plain_results:
                    year_filtered = [item for item in plain_results if _item_year(item) == folder_year]
                    if year_filtered:
                        return _with_twins(year_filtered)
                return twins

        # When the asset has a folder_year, filter plain-key results to only Plex items
        # matching that year. This prevents uploading a 1957 poster to a 2007 Plex item
        # (and vice versa) for same-title movies not tracked in any ARR instance.
        if folder_year is not None and plain_results:
            year_filtered = [item for item in plain_results if _item_year(item) == folder_year]
            if year_filtered:
                return _with_twins(year_filtered)
            # No year match — Plex item not yet scanned or metadata year differs. Only an exact
            # folder twin is trusted; otherwise return empty so the retry handles it.
            return twins
        return plain_results

    def _asset_has_arr_availability(
        self,
        asset: Dict[str, Any],
        inferred_filter: Optional[str],
        arr_availability: Optional[Dict[str, Any]],
        asset_id_keys: Optional[List[str]] = None,
    ) -> Tuple[bool, Optional[str]]:
        if not arr_availability:
            return True, None

        asset_type = str(asset.get("asset_type", "")).lower()
        season_number = asset.get("season_number")

        if inferred_filter == "collection":
            return True, None

        if asset_type == "season" or inferred_filter == "show":
            show_record = self._arr_title_of_folder(arr_availability.get("shows", {}), asset)
            if not isinstance(show_record, dict):
                return True, None

            if asset_type == "season" and season_number is not None:
                has_season = bool(show_record.get("seasons", {}).get(int(season_number), False))
                if not has_season:
                    return False, f"no Sonarr episodes for season {int(season_number):02}"
                return True, None

            if not bool(show_record.get("has_episodes", False)):
                return False, "no Sonarr episodes available"
            return True, None

        if inferred_filter == "movie":
            movies_idx = arr_availability.get("movies", {})
            # The movie's own ids first, then the folder's name and year.
            if asset_id_keys is None:
                asset_id_keys = self._extract_asset_id_keys(asset)
            movie_record = next(
                (movies_idx[k] for k in asset_id_keys if k in movies_idx),
                None,
            ) or self._arr_title_of_folder(movies_idx, asset)
            if not isinstance(movie_record, dict):
                return True, None
            if not bool(movie_record.get("has_file", False)):
                return False, "no Radarr file available"

        return True, None

    def _build_arr_availability_index(self, media_type_filter: Optional[str] = None) -> Dict[str, Any]:
        movies_index: Dict[str, Dict[str, Any]] = {}
        shows_index: Dict[str, Dict[str, Any]] = {}
        incomplete = False  # set when an ARR instance we meant to include couldn't be reached

        normalized_filter = str(media_type_filter or "").strip().lower()
        include_movies = normalized_filter in {"", "movie"}
        include_shows = normalized_filter in {"", "show"}

        if include_movies:
            for instance in self._availability_arr_instances(self.SETTING_RADARR_INSTANCES):
                client = create_arr_client(instance["url"], instance["api_key"], "radarr", logger=None)
                if not client or not client.connect_status:
                    incomplete = True
                    log_warning(
                        LogTags.UPLOADER,
                        f"Radarr '{instance['name']}' ({instance['url']}) unreachable; "
                        "its download status is skipped this run",
                    )
                    continue
                for movie in client.get_parsed_media(include_unmonitored=True):
                    self._record_arr_folder(str(instance.get("name") or ""), movie.get("folder"))
                    movie_keys = self._availability_keys_for_item(
                        title=str(movie.get("title", "")),
                        year=movie.get("year"),
                        folder=str(movie.get("folder", "")),
                        tmdb_id=movie.get("tmdb_id"),
                        imdb_id=movie.get("imdb_id"),
                    )
                    has_file = bool(movie.get("has_file", False))
                    tmdb_id = movie.get("tmdb_id")
                    imdb_id = movie.get("imdb_id")
                    entry: Dict[str, Any] = {
                        "has_file": has_file,
                        "tmdb_id": int(tmdb_id) if isinstance(tmdb_id, int) else None,
                        "imdb_id": str(imdb_id).strip().lower() if isinstance(imdb_id, str) and imdb_id.strip() else None,
                    }
                    for key in movie_keys:
                        existing = movies_index.get(key)
                        # Don't let a no-file entry overwrite an existing file entry
                        # for the same title key (e.g. a future remake with no release
                        # date shadowing an original that already has a file).
                        if existing is None or (has_file and not existing.get("has_file", False)):
                            movies_index[key] = entry

        if include_shows:
            for instance in self._availability_arr_instances(self.SETTING_SONARR_INSTANCES):
                client = create_arr_client(instance["url"], instance["api_key"], "sonarr", logger=None)
                if not client or not client.connect_status:
                    incomplete = True
                    log_warning(
                        LogTags.UPLOADER,
                        f"Sonarr '{instance['name']}' ({instance['url']}) unreachable; "
                        "its download status is skipped this run",
                    )
                    continue
                for show in client.get_parsed_media(include_unmonitored=True):
                    self._record_arr_folder(str(instance.get("name") or ""), show.get("folder"))
                    show_keys = self._availability_keys_for_item(
                        title=str(show.get("title", "")),
                        year=show.get("year"),
                        folder=str(show.get("folder", "")),
                        tvdb_id=show.get("tvdb_id"),
                        imdb_id=show.get("imdb_id"),
                    )
                    seasons: Dict[int, bool] = {}
                    for season in show.get("seasons", []) or []:
                        season_number = season.get("season_number")
                        if season_number is None:
                            continue
                        try:
                            seasons[int(season_number)] = bool(season.get("season_has_episodes", False))
                        except (TypeError, ValueError):
                            continue

                    has_episodes = bool(show.get("has_episodes", False))
                    tvdb_id = show.get("tvdb_id")
                    imdb_id = show.get("imdb_id")
                    show_entry: Dict[str, Any] = {
                        "has_episodes": has_episodes,
                        "seasons": seasons,
                        "tvdb_id": int(tvdb_id) if isinstance(tvdb_id, int) else None,
                        "imdb_id": str(imdb_id).strip().lower() if isinstance(imdb_id, str) and imdb_id.strip() else None,
                    }
                    for key in show_keys:
                        existing = shows_index.get(key)
                        if existing is None or (has_episodes and not existing.get("has_episodes", False)):
                            shows_index[key] = show_entry

        self._arr_availability_incomplete = incomplete
        return {
            "movies": movies_index,
            "shows": shows_index,
        }

    def _availability_keys_for_item(
        self,
        *,
        title: str,
        year: Any,
        folder: str,
        tmdb_id: Any = None,
        imdb_id: Any = None,
        tvdb_id: Any = None,
    ) -> set[str]:
        keys: set[str] = set()
        if folder:
            folder_name = Path(folder).name
            plain_folder_key = normalize_titles(folder_name)
            keys.add(plain_folder_key)
            # Also add year-qualified key when folder contains a year so same-title/different-year
            # items (e.g. "3:10 to Yuma (1957)" vs "3:10 to Yuma (2007)") get distinct index entries.
            folder_year_m = re.search(r'\((\d{4})\)', folder_name)
            if folder_year_m:
                keys.add(f"{plain_folder_key}::{int(folder_year_m.group(1))}")
        if title:
            keys.add(normalize_titles(title))
        if title and year is not None:
            # Use "normalized_title::year" format instead of normalize_titles(f"{title} ({year})")
            # because normalize_titles strips years, making the year-qualified form identical to
            # the plain title key and providing no disambiguation benefit.
            keys.add(f"{normalize_titles(title)}::{year}")
        if tmdb_id is not None:
            normalized = str(tmdb_id).strip().lower()
            if normalized and normalized != "0":
                keys.add(f"id:tmdb:{normalized}")
        if imdb_id is not None:
            normalized = str(imdb_id).strip().lower()
            if normalized:
                keys.add(f"id:imdb:{normalized}")
        if tvdb_id is not None:
            normalized = str(tvdb_id).strip().lower()
            if normalized and normalized != "0":
                keys.add(f"id:tvdb:{normalized}")
        return {key for key in keys if key}

    def _get_arr_instances(self, setting_key: str) -> List[Dict[str, str]]:
        instances = self._load_json_setting(
            setting_key,
            missing_default=[],
            invalid_json_log_level="warning",
        )

        if not isinstance(instances, list):
            return []

        valid: List[Dict[str, str]] = []
        for instance in instances:
            if not isinstance(instance, dict):
                continue
            name = str(instance.get("name", "")).strip()
            url = str(instance.get("url", "")).strip()
            api_key = str(instance.get("api_key", "")).strip()
            if name and url and api_key:
                valid.append({"name": name, "url": url, "api_key": api_key})
        return valid

    def _availability_arr_instances(self, setting_key: str) -> List[Dict[str, str]]:
        """Configured instances for an availability build, narrowed to the firing
        instance when an instance scope is active (webhook path). When no scope is set,
        or the scope doesn't match any instance for this setting (e.g. a Sonarr scope
        while building the movie index), the full list is returned unchanged."""
        instances = self._get_arr_instances(setting_key)
        scope = self._arr_instance_scope
        if not scope:
            return instances
        scoped = [i for i in instances if i["name"].strip().lower() == scope.strip().lower()]
        return scoped or instances

    def _dedupe_plex_items(self, items: List[Any]) -> List[Any]:
        deduped: List[Any] = []
        seen: set[str] = set()

        for item in items:
            rating_key = item.item_id or None
            if rating_key is not None:
                identity = f"rating:{rating_key}"
            else:
                library_identity = self._item_library_key(item) or self._item_library_name(item)
                fallback_parts = [
                    str(item.item_type or ""),
                    str(item.title or ""),
                    str(item.year if item.year is not None else ""),
                    str(library_identity or ""),
                ]
                identity = "fallback:" + "|".join(fallback_parts)

            if identity in seen:
                continue

            seen.add(identity)
            deduped.append(item)

        return deduped

    def _asset_label(self, asset: Dict[str, Any]) -> str:
        display_name = str(asset.get("display_name", "")).strip() or str(asset.get("media_key", "unknown"))
        asset_type = str(asset.get("asset_type", "unknown"))
        season_number = asset.get("season_number")

        if asset_type == "season" and season_number is not None:
            return f"{display_name} (Season {int(season_number):02})"
        if asset_type == "episode":
            return f"{display_name} {card_key(season_number, asset.get('episode_number'))}"
        if asset_type == "main":
            return f"{display_name}"
        return f"{display_name} [{asset_type}]"

    def _humanize_title(self, value: str) -> str:
        cleaned = value.replace("_", " ").replace(".", " ").strip()
        return " ".join(cleaned.split())

    def _describe_show_with_season(self, title: str, season_number: Optional[int]) -> str:
        if season_number is None:
            return title
        return f"{title} (Season {int(season_number):02})"

    def _describe_plex_item(self, item: MediaServerItem) -> str:
        item_type = str(item.item_type or "item")
        title = str(item.title or "Unknown")

        if item_type == "season":
            parent_title = str(item.parent_title or "Unknown")
            season_index = item.index
            if season_index is not None:
                return f"Season: {parent_title} (Season {int(season_index):02})"
            return f"Season: {parent_title}"

        year = item.year
        # A freshly scanned Jellyfin item is named after its folder ("Title (2014)") until its metadata refresh
        if year is not None and not title.rstrip().endswith(f"({year})"):
            return f"{item_type.title()}: {title} ({year})"
        return f"{item_type.title()}: {title}"

    def _classify_plex_item(self, item: MediaServerItem) -> str:
        item_type = str(item.item_type or "").lower()
        if item_type == "movie":
            return "movies"
        if item_type == "show":
            return "shows"
        if item_type == "collection":
            return "collections"
        return "shows"

    def _library_labels_for_items(self, items: List[Any]) -> List[str]:
        labels: set[str] = set()
        for item in items:
            section_title = str(item.library_name or "").strip()
            if section_title:
                labels.add(section_title)

        return sorted(labels)

    def _item_library_name(self, item: MediaServerItem) -> str:
        return str(item.library_name or "").strip()

    def _item_library_key(self, item: MediaServerItem) -> str:
        return str(item.library_key or "")

    def _is_item_cached_for_library(
        self,
        *,
        library_name: str,
        library_key: str,
        uploaded_to_libraries: set[str],
        uploaded_to_library_keys: set[str],
    ) -> bool:
        # Prefer stable library keys whenever available.
        # Legacy cache entries only had names; we intentionally avoid trusting
        # those when a stable key is present to prevent cross-library collisions.
        if library_key:
            return library_key in uploaded_to_library_keys
        if library_name:
            return library_name in uploaded_to_libraries
        return False

    def _apply_expected_edition(
        self, matched_items: List[Any], asset_label: str, file_path: str
    ) -> Tuple[List[Any], bool]:
        """Keep the expected edition's item on edition-aware servers (Plex); other servers pass
        through untouched. Returns (items, waiting): waiting means nothing can take the file yet."""
        if self._expected_edition is None:
            return matched_items, False
        matching, other_editions, other_items = self._edition_split(matched_items)
        if other_editions and not matching:
            waiting_on = ", ".join(sorted({
                f"{self._item_server_label(m)} / {self._item_library_name(m) or 'library'}" for m in other_editions
            }))
            self._edition_pending_on = waiting_on
            if waiting_on != self._edition_wait_said:  # said once a job, not once a file
                self._edition_wait_said = waiting_on
                has = ", ".join(self._edition_words(edition) for edition in sorted({self._movie_edition_title(m) for m in other_editions}))
                log_info(
                    LogTags.UPLOADER,
                    f"{waiting_on} has not scanned {self._edition_words(self._expected_edition)} of {asset_label} in yet (it has {has}); "
                    + ("waiting for it" if not other_items else "sending to the other servers and waiting for it"),
                    file=file_path,
                )
            if not other_items:
                return [], True
        return matching + other_items, False

    def _edition_split(self, items: List[Any]) -> Tuple[List[Any], List[Any], List[Any]]:
        """(the expected edition's copies, a title's other copies on the servers that keep editions
        apart, the items of the other servers). Only Plex keeps a title's editions as separate
        items; Jellyfin has one item per file, and the stale-file check already picked the rescanned one."""
        expected = self._normalize_edition(self._expected_edition)
        matching, other_editions, other_items = [], [], []
        for item in items:
            if not self._item_models_editions(item):
                other_items.append(item)
            elif self._normalize_edition(self._movie_edition_title(item)) == expected:
                matching.append(item)
            else:
                other_editions.append(item)
        return matching, other_editions, other_items

    def _edition_words(self, edition: Optional[str]) -> str:
        return "the copy with no edition" if self._normalize_edition(edition) == self.DEFAULT_EDITION_MOVIE else f"the '{edition}' edition"

    @staticmethod
    def _item_models_editions(item: MediaServerItem) -> bool:
        client = getattr(item, "client", None)
        return client is not None and client.supports(CAP_EDITIONS)

    @staticmethod
    def _edition_tag(item: MediaServerItem) -> str:
        """" [Extended Cut]" after a movie copy's name in a log line; nothing for a copy with no edition."""
        edition = str(getattr(item, "edition_title", None) or "")
        return f" [{edition}]" if edition else ""

    def _movie_edition_title(self, item: MediaServerItem) -> str:
        if item.edition_title:
            return str(item.edition_title)
        return self.DEFAULT_EDITION_MOVIE

    def _get_uploaded_record(self, file_path: str) -> Dict[str, Any]:
        """Return the upload record for a file path, or an empty record if not found or file changed."""
        # Check the per-run in-memory cache first to avoid redundant DB queries.
        if file_path in self._record_cache:
            cached = self._record_cache[file_path]
            return dict(cached) if cached is not None else self._empty_record()

        try:
            db_record = self.db.query(AssetUploadRecord).filter(AssetUploadRecord.file_path == file_path).first()
        except SQLAlchemyError:
            self.db.rollback()
            raise
        if not db_record:
            self._record_cache[file_path] = None
            return self._empty_record()

        # Fast mtime pre-check: a single stat() call (no file read) tells us whether
        # the file has changed since last upload. If mtime matches, skip sha256 entirely.
        # This avoids reading thousands of poster files on every upload run, which was
        # the primary cause of multi-GB page cache accumulation.
        stored_mtime = db_record.file_mtime
        if stored_mtime is not None:
            try:
                current_mtime = os.stat(file_path).st_mtime
                if current_mtime == stored_mtime:
                    # File unchanged — trust the cached record without reading the file.
                    result = db_record.to_dict()
                    try:
                        self.db.expunge(db_record)
                    except Exception:  # nosec B110
                        pass
                    self._record_cache[file_path] = result
                    return dict(result)
            except OSError:
                pass

        # mtime not stored or mtime changed — fall back to sha256 comparison.
        stored_hash = db_record.file_hash
        if stored_hash is not None:
            current_hash = self._compute_file_hash(file_path)
            if current_hash is not None and current_hash != stored_hash:
                # File contents have changed — treat like a fresh file.
                try:
                    self.db.expunge(db_record)
                except Exception:  # nosec B110
                    pass
                self._record_cache[file_path] = None
                return self._empty_record()

        result = db_record.to_dict()

        # Hash matched but mtime wasn't stored yet — write it now so future runs
        # can use the fast mtime pre-check and skip the sha256 file read entirely.
        # Without this, already-cached files (which never go through _mark_uploaded)
        # would fall through to sha256 on every run indefinitely.
        if stored_mtime is None:
            try:
                current_mtime = os.stat(file_path).st_mtime
                db_record.file_mtime = current_mtime
                self.db.commit()
                result["file_mtime"] = current_mtime
            except OSError:
                pass
            except SQLAlchemyError:
                self.db.rollback()

        # Evict the ORM object from the session identity map immediately after extracting
        # the data we need. This prevents thousands of AssetUploadRecord objects from
        # accumulating in the identity map across a full upload run (one per poster file).
        try:
            self.db.expunge(db_record)
        except Exception:  # nosec B110
            pass
        self._record_cache[file_path] = result
        return dict(result)

    def _empty_record(self) -> Dict[str, Any]:
        return {
            "uploaded_to_libraries": [],
            "uploaded_to_library_keys": [],
            "uploaded_to_rating_keys": [],
            "uploaded_editions": [],
            "uploaded_media_types": [],
        }

    @staticmethod
    def _item_rating_key(item: MediaServerItem) -> Optional[str]:
        """Return an item's server id (Plex ratingKey) as a string, or None when unavailable."""
        rating_key = str(item.item_id or "").strip()
        return rating_key or None

    @staticmethod
    def _rating_key_indicates_change(rating_key: Optional[str], uploaded_rating_keys: set[str]) -> bool:
        """True when this item's ratingKey is unseen (re-added). False if no keys recorded yet (baseline) or key unreadable."""
        if not uploaded_rating_keys:
            return False
        if rating_key is None:
            return False
        return rating_key not in uploaded_rating_keys

    @staticmethod
    def _season_tag(show_key: Optional[str], season_key: Optional[str]) -> Optional[str]:
        """Season ids ride in the record's key list as 'season:<show id>:<season id>', so a season
        re-added under an unchanged show (Jellyfin keys items by folder path) is still noticed."""
        return f"season:{show_key}:{season_key}" if show_key and season_key else None

    @classmethod
    def _season_key_indicates_change(cls, show_key: Optional[str], season_key: Optional[str], uploaded_rating_keys: set[str]) -> bool:
        """True when this show already has season ids on record and this season's is not among them.
        No season ids yet for the show is the baseline: record it, no re-upload."""
        tag = cls._season_tag(show_key, season_key)
        if not tag:
            return False
        prefix = f"season:{show_key}:"
        if not any(k.startswith(prefix) for k in uploaded_rating_keys):
            return False
        return tag not in uploaded_rating_keys

    @staticmethod
    def _bundle_tag(item: Optional[MediaServerItem]) -> Optional[str]:
        """Plex: 'bundle:<server id>:<item id>:<guid>', riding in the record's key list. The guid
        names the bundle folder that holds the item's uploads (a season's are in its show's, so
        the show is the item to ask about). A re-match gives the same item a new guid and an
        empty folder, and its uploads stay in the old one. None on other servers and when the
        guid is unknown."""
        client = getattr(item, "client", None)
        if item is None or not item.item_id or getattr(client, "server_type", "") != "plex":
            return None
        identity = bundle_identity(item)
        if not identity:
            return None
        return f"bundle:{getattr(client, 'server_id', '') or ''}:{item.item_id}:{identity[1]}"

    @staticmethod
    def _bundle_tag_owner(tag: str) -> str:
        """'bundle:<server id>:<item id>:', the part of a bundle tag that names the item."""
        return ":".join(tag.split(":", 3)[:3]) + ":"

    @classmethod
    def _bundle_moved(cls, tag: Optional[str], uploaded_rating_keys: set[str]) -> bool:
        """True when the item of this bundle tag has a guid on record and its guid is another
        one now. None on record yet is the baseline: record it, no re-upload."""
        if not tag:
            return False
        owner = cls._bundle_tag_owner(tag)
        if not any(k.startswith(owner) for k in uploaded_rating_keys):
            return False
        return tag not in uploaded_rating_keys

    def _note_bundle(self, file_path: str, tag: Optional[str], uploaded_rating_keys: set[str], *, dry_run: bool) -> None:
        """Record the bundle tag of an already-applied item (no re-upload), so a later re-match
        is noticed. Only the key list is written: the file is not read again."""
        if not tag or tag in uploaded_rating_keys:
            return
        uploaded_rating_keys.add(tag)
        cached = self._record_cache.get(file_path)
        if dry_run or not cached:
            return
        keys = sorted(set(cached.get("uploaded_to_rating_keys", [])) | {tag})
        try:
            self.db.query(AssetUploadRecord).filter(AssetUploadRecord.file_path == file_path).update(
                {AssetUploadRecord.uploaded_to_rating_keys: json.dumps(keys)}
            )
        except SQLAlchemyError as e:
            self.db.rollback()
            log_debug(LogTags.UPLOADER, f"Could not record the Plex ID of an uploaded image: {e}", file=file_path)
            return
        cached["uploaded_to_rating_keys"] = keys
        self._count_pending_write()

    def _said_rematched(self, item: MediaServerItem, label: str, file_path: str) -> None:
        """One line per title and job: every image of a re-matched title goes up again."""
        if self._first_time_said("rematched", item, ""):
            log_info(
                LogTags.UPLOADER,
                f"{label} was re-matched on {self._item_target_label(item)} (new Plex ID): its uploaded images stayed with the old one, uploading them again",
                file=file_path,
            )

    def _record_rating_key_if_new(
        self,
        file_path: str,
        rating_key: Optional[str],
        uploaded_rating_keys: set[str],
        *,
        dry_run: bool,
        library_name: Optional[str] = None,
        library_key: Optional[str] = None,
        edition_title: Optional[str] = None,
        media_type: Optional[str] = None,
    ) -> None:
        """Backfill a ratingKey onto an already-applied item (no re-upload), so a later re-add is detectable. Skips DB write on dry run."""
        if not rating_key or rating_key in uploaded_rating_keys:
            return
        uploaded_rating_keys.add(rating_key)
        if dry_run:
            return
        self._mark_uploaded(
            file_path,
            library_name=library_name,
            library_key=library_key,
            edition_title=edition_title,
            media_type=media_type,
            rating_key=rating_key,
        )

    def _compute_file_hash(self, file_path: str) -> Optional[str]:
        """Compute sha256 hex digest of file contents. Returns None if the file is unreadable."""
        try:
            h = hashlib.sha256()
            with open(file_path, "rb") as f:
                fd = f.fileno()
                # Hint to the kernel: sequential read ahead is helpful.
                try:
                    os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_SEQUENTIAL)
                except (AttributeError, OSError):
                    pass
                for chunk in iter(lambda: f.read(65536), b""):
                    h.update(chunk)
                # Drop from page cache — avoid accumulation across thousands of poster files.
                try:
                    os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED)
                except (AttributeError, OSError):
                    pass
            return h.hexdigest()
        except Exception:
            return None

    @staticmethod
    def _drop_file_cache(file_path: str) -> None:
        """Advise the kernel to evict a file's pages from the page cache after upload."""
        try:
            with open(file_path, "rb") as f:
                os.posix_fadvise(f.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
        except Exception:  # nosec B110
            pass

    def _mark_uploaded(
        self,
        file_path: str,
        library_name: Optional[str] = None,
        library_key: Optional[str] = None,
        edition_title: Optional[str] = None,
        media_type: Optional[str] = None,
        rating_key: Optional[str] = None,
        season_key: Optional[str] = None,
        bundle_tag: Optional[str] = None,
    ) -> None:
        existing_record = self._get_uploaded_record(file_path)
        libraries = set(existing_record["uploaded_to_libraries"])
        library_keys = set(existing_record.get("uploaded_to_library_keys", []))
        rating_keys = set(existing_record.get("uploaded_to_rating_keys", []))
        editions = set(existing_record["uploaded_editions"])
        media_types = set(existing_record["uploaded_media_types"])

        if library_name:
            libraries.add(library_name)
        if library_key:
            library_keys.add(library_key)
        if rating_key:
            rating_keys.add(str(rating_key))
        if rating_key and season_key:
            rating_keys.add(self._season_tag(str(rating_key), str(season_key)))
        if bundle_tag:  # the item has one bundle: the guid it had before goes
            owner = self._bundle_tag_owner(bundle_tag)
            rating_keys = {k for k in rating_keys if not k.startswith(owner)} | {bundle_tag}
        if edition_title:
            editions.add(edition_title)
        if media_type:
            media_types.add(media_type)

        file_hash = self._compute_file_hash(file_path)
        try:
            file_mtime: Optional[float] = os.stat(file_path).st_mtime
        except OSError:
            file_mtime = None

        try:
            db_record = self.db.query(AssetUploadRecord).filter(AssetUploadRecord.file_path == file_path).first()
            if db_record:
                db_record.file_hash = file_hash
                db_record.file_mtime = file_mtime
                db_record.uploaded_to_libraries = json.dumps(sorted(libraries))
                db_record.uploaded_to_library_keys = json.dumps(sorted(library_keys))
                db_record.uploaded_to_rating_keys = json.dumps(sorted(rating_keys))
                db_record.uploaded_editions = json.dumps(sorted(editions))
                db_record.uploaded_media_types = json.dumps(sorted(media_types))
            else:
                db_record = AssetUploadRecord(
                    file_path=file_path,
                    file_hash=file_hash,
                    file_mtime=file_mtime,
                    uploaded_to_libraries=json.dumps(sorted(libraries)),
                    uploaded_to_library_keys=json.dumps(sorted(library_keys)),
                    uploaded_to_rating_keys=json.dumps(sorted(rating_keys)),
                    uploaded_editions=json.dumps(sorted(editions)),
                    uploaded_media_types=json.dumps(sorted(media_types)),
                )
                self.db.add(db_record)

            self.db.commit()
        except SQLAlchemyError:
            self.db.rollback()
            raise

        updated = {
            "uploaded_to_libraries": sorted(libraries),
            "uploaded_to_library_keys": sorted(library_keys),
            "uploaded_to_rating_keys": sorted(rating_keys),
            "uploaded_editions": sorted(editions),
            "uploaded_media_types": sorted(media_types),
        }
        if file_hash is not None:
            updated["file_hash"] = file_hash
        if file_mtime is not None:
            updated["file_mtime"] = file_mtime
        self._record_cache[file_path] = updated

    def _persist_upload_cache(self) -> None:
        """Prune DB records for local files that no longer exist on disk."""
        rows = self.db.query(AssetUploadRecord.file_path).all()
        stale_paths: list[str] = []
        existing_path_count = 0

        for row in rows:
            if Path(row.file_path).exists():
                existing_path_count += 1
            else:
                stale_paths.append(row.file_path)

        if not stale_paths:
            return

        if not existing_path_count:
            log_warning(
                LogTags.UPLOADER,
                "Skipping stale upload record pruning: file paths are not resolvable in this runtime",
                total_records=len(rows),
                stale_candidates=len(stale_paths),
            )
            return

        self.db.query(AssetUploadRecord).filter(
            AssetUploadRecord.file_path.in_(stale_paths)
        ).delete(synchronize_session=False)
        for path in stale_paths:
            self._record_cache.pop(path, None)

        self.db.commit()

        log_info(
            LogTags.UPLOADER,
            f"Pruned {len(stale_paths)} stale upload records",
            removed_stale=len(stale_paths),
            remaining=existing_path_count,
        )

    def _clear_upload_cache(self) -> None:
        self.db.query(AssetUploadRecord).delete()
        self.db.commit()
        self._record_cache = {}
        clear_server_posters(self.db)
        self._server_posters = None

    def forget_uploads(self, library_keys: Set[str], kinds: List[str]) -> int:
        """After a reset on some libraries: drop those libraries from the records of the files of
        the reset kinds (posters, or an artwork kind), so the next run sends them there again and
        nowhere else. A record left with no library goes; a legacy record with names only can't
        say which server it covers, so it goes too. Returns the records touched."""
        keys = {str(k) for k in library_keys if k}
        wanted = set(kinds)
        if not keys or not wanted:
            return 0
        touched = 0
        for record in self.db.query(AssetUploadRecord).all():
            name = os.path.basename(record.file_path)
            kind = IMAGE_KIND_CARD if card_numbers(name) else artwork_type_of(name) or IMAGE_KIND_POSTER
            if kind not in wanted:
                continue
            try:
                current = set(json.loads(record.uploaded_to_library_keys or "[]"))
            except (json.JSONDecodeError, TypeError):
                current = set()
            remaining = current - keys
            if current and remaining == current:
                continue
            touched += 1
            if remaining:
                record.uploaded_to_library_keys = json.dumps(sorted(remaining))
            else:
                self.db.delete(record)
            self._record_cache.pop(record.file_path, None)
        if touched:
            self.db.commit()
        return touched
