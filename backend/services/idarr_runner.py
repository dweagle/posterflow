from __future__ import annotations

import csv
import hashlib
import json
import re
import shutil
import threading
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from functools import wraps
from difflib import SequenceMatcher
from datetime import datetime, timedelta, timezone
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable

import requests
from PIL import Image, UnidentifiedImageError
from sqlalchemy import and_, or_
from sqlalchemy.orm import Session

from core.config import settings as app_settings
from core.logging import LogTags, hold_lines, log_debug, log_error, log_info, log_warning, written_now
from models.artwork_drive import ITEM_ARTWORK_TYPES
from models.idarr import (
    IdarrAssetCache,
    IdarrPendingMatch,
    build_idarr_asset_key,
    build_idarr_scope_token,
    make_pending_entry_payload,
    normalize_idarr_asset_type,
    normalize_idarr_ignored_entry,
    strip_idarr_conflict_token,
    upsert_idarr_asset_cache,
    upsert_idarr_pending_match,
)
from models.setting import get_setting
from services import tmdb
from util.data.normalization import normalize_titles
from util.fs_scan import iter_file_entries
from util.image_types import SOURCE_EXTENSIONS
from util.id_providers import ID_FIELDS, ID_PROVIDER_PATTERN
from util.media_types import LIBRARY_TYPES, TITLE_TMDB_TYPES, TITLE_TYPES, TMDB_TITLE_TYPES, TMDB_TYPES
from util.side_by_side import WORKERS, LogTurns, SideBySide

IMAGE_EXTENSIONS = SOURCE_EXTENSIONS
UNSUPPORTED_IMAGE_EXTENSIONS = {".svg", ".gif", ".bmp", ".tiff", ".tif", ".ico", ".heic", ".heif", ".avif", ".eps"}
TMDB_ID_REGEX = re.compile(r"tmdb[-_\s]?(\d+)", re.IGNORECASE)
TVDB_ID_REGEX = re.compile(r"tvdb[-_\s]?(\d+)", re.IGNORECASE)
IMDB_ID_REGEX = re.compile(r"imdb[-_\s]?(tt\d+)", re.IGNORECASE)
YEAR_REGEX = re.compile(r"\((\d{4})\)")
MALFORMED_YEAR_OPEN_PAREN_REGEX = re.compile(r"\((\d{4})(?!\d)(?!\s*\))")
MALFORMED_YEAR_CLOSE_PAREN_REGEX = re.compile(r"(?<!\()(?<!\d)(\d{4})\)")
YEAR_IN_COLLECTION_TITLE_REGEX = re.compile(r"\s*\((\d{4})\)(?=\s*Collection\b)", re.IGNORECASE)


def repair_year_parens(stem: str) -> str:
    """Balance a single dangling year parenthesis from an interrupted/partial rename, e.g.
    ``"Title (2025"`` or ``"Title 2025)"`` → ``"Title (2025)"``.

    Only acts when the stem's parentheses are unbalanced, so a legitimately-parenthesised title
    (e.g. ``"Movie (Anthology 2025)"``) is never altered. A bare year with no parens
    (``"Title 2025"``) is intentionally left alone — a 4-digit number isn't necessarily a year
    (e.g. ``"Blade Runner 2049"``), and the ``(YYYY)`` convention is what disambiguates it.
    """
    opens = stem.count("(")
    closes = stem.count(")")
    if opens > closes:
        return MALFORMED_YEAR_OPEN_PAREN_REGEX.sub(r"(\1)", stem, count=1)
    if closes > opens:
        return MALFORMED_YEAR_CLOSE_PAREN_REGEX.sub(r"(\1)", stem, count=1)
    return stem
COLLECTION_REGEX = re.compile(r"collection", re.IGNORECASE)
SEASON_REGEX = re.compile(r"(?:\s*-\s*Season\s*\d+|_Season\d{1,2}|\s*-\s*Specials|_Specials)", re.IGNORECASE)
SEASON_SUFFIX_REGEX = re.compile(r"(?:\s*-\s*Season\s*\d+|_Season\d{1,2}|\s*-\s*Specials|_Specials)", re.IGNORECASE)
ASSET_SUBTYPE_SUFFIX_REGEX = re.compile(r"\s*-\s*(?:logo|background|squareart)s?\s*$", re.IGNORECASE)
# An episode card ends with its episode: "Show (2020) - S01E01" (also "_S01E01", "S1E1").
CARD_SUFFIX_REGEX = re.compile(r"(?:\s*-\s*|_)S(\d+)E(\d+)\s*$", re.IGNORECASE)
ID_TAG_BLOCK_REGEX = re.compile(r"\{(?:" + ID_PROVIDER_PATTERN + r")-[^}]+\}", re.IGNORECASE)
SETTING_MAKER_IDARR_IGNORED_TITLES = "maker_tools_idarr_ignored_titles"


class RateLimitException(Exception):
    def __init__(self, period_remaining: float):
        self.period_remaining = max(0.0, float(period_remaining))
        super().__init__(f"Rate limit exceeded. Retry after {self.period_remaining:.2f}s")


class TmdbUnavailableError(Exception):
    """Abort an IDarr run after too many consecutive TMDB failures (outage) instead of grinding through every asset."""

    def __init__(self, consecutive: int, reason: str) -> None:
        self.consecutive = consecutive
        self.reason = reason
        super().__init__(
            f"Aborted IDarr: {consecutive} TMDB requests failed in a row ({reason}) — the API appears to be down. Try again later."
        )


def sleep_and_notify(func):
    @wraps(func)
    def wrapper(*args, **kwargs):
        while True:
            try:
                return func(*args, **kwargs)
            except RateLimitException as exc:
                log_warning(LogTags.IDARR, f"Rate limit hit, sleeping for {exc.period_remaining:.2f} seconds")
                time.sleep(exc.period_remaining)

    return wrapper


def is_recent(last_checked_at: datetime | None, days: int) -> bool:
    if not isinstance(last_checked_at, datetime):
        return False
    if days <= 0:
        return False
    reference = last_checked_at
    if reference.tzinfo is None:
        reference = reference.replace(tzinfo=timezone.utc)
    return reference >= datetime.now(timezone.utc) - timedelta(days=days)


def rechecks_put_off(rows: Iterable[Any], days: int, limit: int | None) -> set[int]:
    """The ids of the cache rows whose periodic recheck waits for a later run. With a limit set,
    a run rechecks that many of its titles at most, the longest unchecked first, so titles first
    seen on one day do not all fall due in one run. Without one, none waits. A title never
    checked is not put off."""
    if not isinstance(limit, int) or limit < 1:
        return set()
    stale = {row.id: row for row in rows if isinstance(row.last_checked_at, datetime) and not is_recent(row.last_checked_at, days)}
    oldest_first = sorted(stale.values(), key=lambda row: row.last_checked_at.replace(tzinfo=None))
    return {row.id for row in oldest_first[limit:]}


def ensure_title_year(
    title: str | None,
    year: int | None,
    asset_type: str | None = None,
) -> tuple[str, int | None, str]:
    normalized_title = str(title or "").strip()
    normalized_year = int(year) if isinstance(year, int) else None

    normalized_type = str(asset_type or "").strip().lower()
    if normalized_type not in TITLE_TYPES:
        normalized_type = "collection" if normalized_year is None else "movie"

    return normalized_title, normalized_year, normalized_type


def normalize_cache_key(title: str | None) -> str:
    return normalize_titles(str(title or "").strip())


@dataclass
class IdarrRunnerResult:
    success: bool
    message: str
    stats: dict[str, Any] | None = None
    warnings: list[str] | None = None
    unmatched_assets: list[dict[str, Any]] | None = None
    details: dict[str, Any] | None = None


class IdarrRunner:
    """Native in-app Idarr workflow implementation.

    This runner is intentionally independent from Asset Renamer and keeps
    all Idarr processing in this dedicated service.
    """

    def __init__(self, db: Session) -> None:
        self.db = db
        self._scope_token: str | None = None
        self._pending_resolved_mid_run: int = 0

    TMDB_ABORT_AFTER_CONSECUTIVE_FAILURES = tmdb.DOWN_AFTER_FAILURES_IN_A_ROW  # give up the run if TMDB fails this many times in a row
    LOOKUP_WORKERS = WORKERS  # titles a run checks against TMDB at once
    _tmdb_failure_lock = threading.Lock()
    _tmdb_consecutive_failures = 0
    _tmdb_last_failure_reason = ""
    CACHE_RENAME_HISTORY_MAX_ENTRIES = 20

    @classmethod
    def _compact_rename_history(cls, value: Any) -> list[dict[str, str]]:
        if not isinstance(value, list):
            return []

        normalized: list[dict[str, str]] = []
        for entry in value:
            if not isinstance(entry, dict):
                continue
            from_name = str(entry.get("from") or "").strip()
            to_name = str(entry.get("to") or "").strip()
            timestamp = str(entry.get("timestamp") or "").strip()
            if not from_name or not to_name:
                continue
            normalized.append(
                {
                    "from": from_name,
                    "to": to_name,
                    "timestamp": timestamp,
                }
            )

        if len(normalized) <= cls.CACHE_RENAME_HISTORY_MAX_ENTRIES:
            return normalized
        return normalized[-cls.CACHE_RENAME_HISTORY_MAX_ENTRIES :]

    @staticmethod
    def _extract_season_label(path_text: str) -> str | None:
        raw = str(path_text or "")
        normalized = raw.replace("\\", "/")
        season_match = re.search(
            r"(?:^|[^a-z0-9])season(?:\s|_|-)*(\d{1,4})(?:[^a-z0-9]|$)",
            normalized,
            re.IGNORECASE,
        )
        if season_match:
            season_number = season_match.group(1)
            try:
                return f"Season {int(str(season_number))}"
            except Exception:
                return "Season"
        if re.search(r"(?:^|[^a-z0-9])specials(?:[^a-z0-9]|$)", normalized, re.IGNORECASE):
            return "Specials"
        return None

    @staticmethod
    def _format_season_labels(labels: set[str]) -> str:
        if not labels:
            return "single poster"

        def _sort_key(label: str) -> tuple[int, int, str]:
            season_number_match = re.match(r"Season\s+(\d+)", str(label), re.IGNORECASE)
            if season_number_match:
                return (0, int(season_number_match.group(1)), str(label))
            if str(label).lower() == "specials":
                return (1, 0, str(label))
            return (2, 0, str(label))

        return ", ".join(sorted(labels, key=_sort_key))

    @staticmethod
    def _format_artwork_subtypes(labels: set[str]) -> str:
        order = {"logo": 0, "background": 1, "squareart": 2, "card": 3}
        return ", ".join(sorted(labels, key=lambda s: order.get(s, 99)))

    @staticmethod
    def _grouped_scope_label(season_labels: set[str], subtype_labels: set[str]) -> str:
        # Asset-drive items group by artwork type; poster items group by season.
        if subtype_labels:
            return f"artwork: {IdarrRunner._format_artwork_subtypes(subtype_labels)}"
        return f"grouped posters: {IdarrRunner._format_season_labels(season_labels)}"

    @staticmethod
    def _normalize_with_aliases(value: str) -> str:
        canonical_aliases = {
            "&": "and",
            "and": "and",
            "vs.": "versus",
            "vs": "versus",
            "ep.": "episode",
            "ep": "episode",
            "vol.": "volume",
            "vol": "volume",
            "pt.": "part",
            "pt": "part",
            "dr.": "doctor",
            "dr": "doctor",
            "doctor": "doctor",
        }

        normalized = re.sub(r"[’'`ʹʼ]", "", str(value or ""))
        normalized = normalized.replace(":", "").replace("/", "")
        normalized = unicodedata.normalize("NFKD", normalized).encode("ASCII", "ignore").decode()

        words = re.split(r"(\W+)", normalized)
        mapped = [canonical_aliases.get(token.lower(), token.lower()) if token.strip() else token for token in words]
        return re.sub(r"\s+", " ", "".join(mapped)).strip().lower()

    @staticmethod
    def _format_elapsed(elapsed_seconds: int) -> str:
        if elapsed_seconds < 60:
            return f"{elapsed_seconds}s"
        if elapsed_seconds < 3600:
            mins, secs = divmod(elapsed_seconds, 60)
            return f"{mins}m {secs}s"
        hours, rem = divmod(elapsed_seconds, 3600)
        mins, secs = divmod(rem, 60)
        return f"{hours}h {mins}m {secs}s"

    @staticmethod
    def _asset_type_aliases(asset_type: str) -> set[str]:
        normalized = str(asset_type or "").strip().lower()
        if normalized in {"movie", "movies"}:
            return {"movie", "movies"}
        if normalized in {"show", "shows", "tv", "season", "seasons"}:
            return {"show", "shows", "tv", "season", "seasons"}
        if normalized in {"collection", "collections"}:
            return {"collection", "collections"}
        return {normalized} if normalized else set()

    @staticmethod
    def _expand_asset_key_aliases(asset_key: str) -> set[str]:
        raw_key = str(asset_key or "").strip()
        if not raw_key:
            return set()

        # Works on both key shapes (title-keyed ``type::title::year`` and ID-keyed
        # ``type::tmdb=<id>``) by swapping only the type prefix.
        type_part, sep, rest = raw_key.partition("::")
        if not sep or not type_part or not rest:
            return {raw_key}

        aliases = IdarrRunner._asset_type_aliases(type_part)

        movie_aliases = IdarrRunner._asset_type_aliases("movie")
        show_aliases = IdarrRunner._asset_type_aliases("show")
        collection_aliases = IdarrRunner._asset_type_aliases("collection")
        # Runner typing can flip between concrete types across runs (movie↔show, and
        # collection-named files demoted by stale cache hints), so any concrete type
        # expands to all of them — the title/id part still has to match exactly.
        if aliases & (movie_aliases | show_aliases | collection_aliases):
            aliases = aliases | movie_aliases | show_aliases | collection_aliases

        if "pending" in aliases:
            aliases = aliases | movie_aliases | show_aliases | collection_aliases | {"pending"}

        expanded = {f"{alias}::{rest}" for alias in aliases if alias}
        expanded.add(raw_key)
        return expanded

    @staticmethod
    def _normalize_asset_type(asset_type: str | None) -> str | None:
        """Delegate to the canonical model-level normalizer."""
        return normalize_idarr_asset_type(asset_type)

    @staticmethod
    def _normalize_filter_type(filter_type: str | None) -> str | None:
        """Delegate to the canonical model-level normalizer (same value set)."""
        return normalize_idarr_asset_type(filter_type)

    def _apply_asset_filters(self, assets: list[dict[str, Any]], config_data: dict[str, Any]) -> list[dict[str, Any]]:
        if not bool(config_data.get("filter", False)):
            return assets

        filtered = list(assets)

        requested_type = self._normalize_filter_type(config_data.get("type"))
        if requested_type:
            filtered = [asset for asset in filtered if str(asset.get("type") or "").strip().lower() == requested_type]

        requested_year = config_data.get("year")
        if isinstance(requested_year, int):
            filtered = [asset for asset in filtered if isinstance(asset.get("year"), int) and int(asset.get("year")) == requested_year]

        requested_contains = str(config_data.get("contains") or "").strip().lower()
        if requested_contains:
            filtered = [
                asset
                for asset in filtered
                if requested_contains in str(asset.get("title") or "").strip().lower()
            ]

        requested_id = str(config_data.get("id") or "").strip().lower()
        if requested_id:
            prefix, _, raw_value = requested_id.partition("-")
            if prefix == "tmdb" and raw_value.isdigit():
                requested_tmdb = int(raw_value)
                filtered = [asset for asset in filtered if isinstance(asset.get("tmdb_id"), int) and int(asset.get("tmdb_id")) == requested_tmdb]
            elif prefix == "tvdb" and raw_value.isdigit():
                requested_tvdb = int(raw_value)
                filtered = [asset for asset in filtered if isinstance(asset.get("tvdb_id"), int) and int(asset.get("tvdb_id")) == requested_tvdb]
            elif prefix == "imdb" and raw_value:
                filtered = [
                    asset
                    for asset in filtered
                    if str(asset.get("imdb_id") or "").strip().lower() == raw_value
                ]

        return filtered

    def filter_items(self, assets: list[dict[str, Any]], config_data: dict[str, Any]) -> list[dict[str, Any]]:
        return self._apply_asset_filters(assets, config_data)

    def _validate_source_dir(self, config_data: dict[str, Any]) -> Path:
        source = Path(str(config_data.get("source_dir") or "").strip())
        if not source.exists() or not source.is_dir():
            raise ValueError(f"Processing source folder not found: {source}")
        return source

    @staticmethod
    def _extract_selected_source_filenames(config_data: dict[str, Any]) -> set[str]:
        raw_values = config_data.get("source_filenames")
        if not isinstance(raw_values, list):
            return set()

        selected: set[str] = set()
        for raw_value in raw_values:
            filename = Path(str(raw_value or "")).name.strip()
            if not filename:
                continue
            selected.add(filename.lower())
        return selected

    @staticmethod
    def _asset_matches_selected_file(asset: dict[str, Any], selected_filenames: set[str]) -> bool:
        file_path = asset.get("file_path")
        if not isinstance(file_path, Path):
            return False
        return file_path.name.strip().lower() in selected_filenames

    def _asset_key_in_scope(self, asset_key: str | None) -> bool:
        key = str(asset_key or "").strip()
        if not key:
            return False
        if self._scope_token:
            return key.endswith(f"::scope={self._scope_token}")
        return "::scope=" not in key

    def _cache_query(self):
        query = self.db.query(IdarrAssetCache)
        if self._scope_token:
            return query.filter(IdarrAssetCache.asset_key.like(f"%::scope={self._scope_token}"))
        return query.filter(~IdarrAssetCache.asset_key.like("%::scope=%"))

    def _cache_rows(self, asset_keys: Iterable[str]) -> dict[str, IdarrAssetCache | None]:
        """This scope's cache row for each key, None where the table holds none."""
        rows: dict[str, IdarrAssetCache | None] = dict.fromkeys(asset_keys)
        wanted = list(rows)
        for start in range(0, len(wanted), 500):
            for row in self._cache_query().filter(IdarrAssetCache.asset_key.in_(wanted[start:start + 500])):
                rows[row.asset_key] = row
        return rows

    def _pending_query(self):
        query = self.db.query(IdarrPendingMatch)
        if self._scope_token:
            return query.filter(IdarrPendingMatch.asset_key.like(f"%::scope={self._scope_token}"))
        return query.filter(~IdarrPendingMatch.asset_key.like("%::scope=%"))

    def _ensure_idarr_tables_ready(self) -> None:
        try:
            bind = self.db.get_bind()
            if bind is None:
                return
            IdarrAssetCache.__table__.create(bind=bind, checkfirst=True)
            IdarrPendingMatch.__table__.create(bind=bind, checkfirst=True)
        except Exception as exc:
            log_warning(LogTags.IDARR, f"Failed to ensure IDarr cache tables exist: {exc}")
            raise

    @staticmethod
    def _parse_asset(file_path: Path) -> dict[str, Any]:
        stem = repair_year_parens(file_path.stem)
        lower_stem = stem.lower()

        tmdb_match = TMDB_ID_REGEX.search(lower_stem)
        tvdb_match = TVDB_ID_REGEX.search(lower_stem)
        imdb_match = IMDB_ID_REGEX.search(lower_stem)

        year_match = YEAR_REGEX.search(stem)
        year = int(year_match.group(1)) if year_match else None

        clean_title = re.sub(r"\{[^{}]*\}", "", stem)
        if COLLECTION_REGEX.search(lower_stem):
            if not YEAR_IN_COLLECTION_TITLE_REGEX.search(clean_title):
                clean_title = YEAR_REGEX.sub("", clean_title)
        else:
            clean_title = YEAR_REGEX.sub("", clean_title)
        clean_title = clean_title.strip()

        is_series = bool(SEASON_REGEX.search(stem) or tvdb_match)
        is_collection = year is None and not is_series

        if COLLECTION_REGEX.search(lower_stem) or is_collection:
            asset_type = "collection"
            type_is_inferred = False
        elif is_series:
            asset_type = "show"
            type_is_inferred = False  # Explicit hint (season suffix or TVDB tag)
        else:
            asset_type = "movie"
            # No explicit type signal — type is a guess; enrichment will search both endpoints
            type_is_inferred = not bool(tmdb_match or imdb_match)

        has_id = bool(tmdb_match or tvdb_match or imdb_match)

        normalized_title, normalized_year, normalized_type = ensure_title_year(clean_title or stem, year, asset_type)

        return {
            "file_path": file_path,
            "title": normalized_title,
            "year": normalized_year,
            "type": normalized_type,
            "type_is_inferred": type_is_inferred,
            "tmdb_id": int(tmdb_match.group(1)) if tmdb_match else None,
            "tvdb_id": int(tvdb_match.group(1)) if tvdb_match else None,
            "imdb_id": imdb_match.group(1) if imdb_match else None,
            "has_id": has_id,
        }

    @staticmethod
    def parse_file_group(group_assets: list[dict[str, Any]]) -> dict[str, Any]:
        if not group_assets:
            return {
                "title": "",
                "year": None,
                "base_lower": "",
                "tmdb_id": None,
                "tvdb_id": None,
                "imdb_id": None,
            }

        base_stem = str(group_assets[0]["file_path"].stem)
        base_group_stem = SEASON_REGEX.split(base_stem)[0].strip() or base_stem
        base_group_stem_lower = base_group_stem.lower()

        title = re.sub(r"{(" + ID_PROVIDER_PATTERN + r")-[^}]+}", "", base_group_stem)
        if COLLECTION_REGEX.search(base_group_stem_lower):
            if not YEAR_IN_COLLECTION_TITLE_REGEX.search(title):
                title = YEAR_REGEX.sub("", title)
            title = title.strip()
        else:
            title = YEAR_REGEX.sub("", title).strip()

        year_match = YEAR_REGEX.search(base_group_stem)
        group_year = int(year_match.group(1)) if year_match else None

        base_lower = base_group_stem.lower()
        tmdb_match = TMDB_ID_REGEX.search(base_lower)
        tvdb_match = TVDB_ID_REGEX.search(base_lower)
        imdb_match = IMDB_ID_REGEX.search(base_lower)

        return {
            "title": title,
            "year": group_year,
            "base_lower": base_lower,
            "tmdb_id": int(tmdb_match.group(1)) if tmdb_match else None,
            "tvdb_id": int(tvdb_match.group(1)) if tvdb_match else None,
            "imdb_id": imdb_match.group(1) if imdb_match else None,
        }

    @staticmethod
    def _flat_source_images(source_dir: Path, only_filenames: set[str] | None = None) -> list[Path]:
        """Top-level image files of a source folder, name-sorted, dotfiles out. The listing
        supplies the type, so this costs no per-file stat on a network share."""
        return [
            Path(entry.path)
            for entry in sorted(iter_file_entries(source_dir, IMAGE_EXTENSIONS, recursive=False, strict=True), key=lambda e: e.name)
            if not entry.name.startswith(".")
            and (only_filenames is None or entry.name.strip().lower() in only_filenames)
        ]

    def _scan_assets(self, source_dir: Path, only_filenames: set[str] | None = None) -> list[dict[str, Any]]:
        assets: list[dict[str, Any]] = []
        grouped_indexes: dict[str, list[int]] = {}

        for entry in self._flat_source_images(source_dir, only_filenames):
            asset = self._parse_asset(entry)
            assets.append(asset)

            group_title = SEASON_REGEX.split(entry.stem)[0].strip()
            if not group_title:
                group_title = entry.stem
            group_key = self._normalize_with_aliases(group_title)
            grouped_indexes.setdefault(group_key, []).append(len(assets) - 1)

        if only_filenames is None:
            cache_rows = self._load_all_cache_rows("index build")
        else:
            cache_rows = self._load_cache_rows_for_selected(assets, grouped_indexes, only_filenames)
        filename_cache_index = self._load_cache_filename_index(rows=cache_rows)
        group_cache_hints = self._load_group_cache_hints(rows=cache_rows)
        tracked_now = self._current_tracked_filenames(cache_rows)
        for asset in assets:
            asset["_previously_tracked"] = str(asset["file_path"].name).strip().lower() in tracked_now

        for indexes in grouped_indexes.values():
            if not indexes:
                continue

            group_assets = [assets[index] for index in indexes]
            parsed_group = self.parse_file_group(group_assets)
            title = str(parsed_group.get("title") or "")
            group_year = parsed_group.get("year") if isinstance(parsed_group.get("year"), int) else None
            base_lower = str(parsed_group.get("base_lower") or "")
            group_tmdb_id = parsed_group.get("tmdb_id") if isinstance(parsed_group.get("tmdb_id"), int) else None
            group_tvdb_id = parsed_group.get("tvdb_id") if isinstance(parsed_group.get("tvdb_id"), int) else None
            group_imdb_id = parsed_group.get("imdb_id") if isinstance(parsed_group.get("imdb_id"), str) else None
            cache_type: str | None = None

            group_cache_hint: dict[str, Any] | None = None
            normalized_group_title = self._normalize_with_aliases(title)
            # Intrinsic media type from the filename only (pre-cache), used to reject
            # cross-type by_tmdb collisions.
            group_has_season = any(SEASON_REGEX.search(str(a["file_path"].stem)) for a in group_assets)
            if group_has_season or isinstance(group_tvdb_id, int):
                file_intrinsic_type: str | None = "show"
            elif isinstance(group_year, int):
                file_intrinsic_type = "movie"
            elif COLLECTION_REGEX.search(base_lower):
                file_intrinsic_type = "collection"
            else:
                file_intrinsic_type = None
            if isinstance(group_tmdb_id, int):
                tmdb_candidates = group_cache_hints.get("by_tmdb", {}).get(group_tmdb_id, [])
                if isinstance(tmdb_candidates, list):
                    best_hint: dict[str, Any] | None = None
                    best_rank = -1
                    for candidate in tmdb_candidates:
                        if not isinstance(candidate, dict):
                            continue
                        if not self._by_tmdb_hint_is_compatible(
                            candidate, file_type=file_intrinsic_type, normalized_title=normalized_group_title,
                            year=group_year if isinstance(group_year, int) else None,
                        ):
                            continue
                        candidate_title = str(candidate.get("normalized_title") or "")
                        candidate_year = candidate.get("year") if isinstance(candidate.get("year"), int) else None
                        exact_title = bool(candidate_title and candidate_title == normalized_group_title)
                        exact_year = bool(isinstance(group_year, int) and isinstance(candidate_year, int) and group_year == candidate_year)

                        rank = int(candidate.get("_rank") or 0)
                        if exact_title and exact_year:
                            rank += 100
                        elif exact_title:
                            rank += 50

                        if rank > best_rank:
                            best_rank = rank
                            best_hint = candidate
                    group_cache_hint = best_hint
            if not group_cache_hint:
                hint_key = f"{normalized_group_title}::{group_year if isinstance(group_year, int) else ''}"
                candidate_hint = group_cache_hints.get("by_title_year", {}).get(hint_key)
                if candidate_hint is not None:
                    # Guard: if the group already has a known TMDB ID and the title/year
                    # hint has a *different* TMDB ID, this is a distinct title that merely
                    # shares the same title/year (e.g. two movies titled "Spiral (2019)").
                    # Skip the hint so we don't inherit the wrong imdb_id from it.
                    hint_tmdb = int(candidate_hint["tmdb_id"]) if isinstance(candidate_hint.get("tmdb_id"), int) else None
                    if group_tmdb_id is None or hint_tmdb is None or group_tmdb_id == hint_tmdb:
                        group_cache_hint = candidate_hint

            if group_cache_hint:
                cache_type = self._normalize_asset_type(str(group_cache_hint.get("asset_type") or ""))
                if group_tmdb_id is None and isinstance(group_cache_hint.get("tmdb_id"), int):
                    group_tmdb_id = int(group_cache_hint["tmdb_id"])
                if group_tvdb_id is None and isinstance(group_cache_hint.get("tvdb_id"), int):
                    group_tvdb_id = int(group_cache_hint["tvdb_id"])
                if group_imdb_id is None and isinstance(group_cache_hint.get("imdb_id"), str):
                    candidate_imdb = str(group_cache_hint["imdb_id"])
                    if candidate_imdb.startswith("tt"):
                        group_imdb_id = candidate_imdb

            if group_tmdb_id is None:
                group_tmdb_id = next(
                    (int(asset["tmdb_id"]) for asset in group_assets if isinstance(asset.get("tmdb_id"), int)),
                    None,
                )
            if group_tvdb_id is None:
                group_tvdb_id = next(
                    (int(asset["tvdb_id"]) for asset in group_assets if isinstance(asset.get("tvdb_id"), int)),
                    None,
                )
            if group_imdb_id is None:
                group_imdb_id = next(
                    (
                        str(asset["imdb_id"])
                        for asset in group_assets
                        if isinstance(asset.get("imdb_id"), str) and str(asset.get("imdb_id")).startswith("tt")
                    ),
                    None,
                )

            if group_tmdb_id is None or group_tvdb_id is None or group_imdb_id is None:
                cache_hit: dict[str, Any] | None = None
                for asset in group_assets:
                    file_name_key = str(asset["file_path"].name).strip().lower()
                    if not file_name_key:
                        continue
                    indexed = filename_cache_index.get(file_name_key)
                    if indexed:
                        cache_hit = indexed
                        break

                if cache_hit:
                    cache_type = cache_type or self._normalize_asset_type(str(cache_hit.get("asset_type") or ""))
                    if group_tmdb_id is None and isinstance(cache_hit.get("tmdb_id"), int):
                        group_tmdb_id = int(cache_hit["tmdb_id"])
                    if group_tvdb_id is None and isinstance(cache_hit.get("tvdb_id"), int):
                        group_tvdb_id = int(cache_hit["tvdb_id"])
                    if group_imdb_id is None and isinstance(cache_hit.get("imdb_id"), str):
                        candidate_imdb = str(cache_hit["imdb_id"])
                        if candidate_imdb.startswith("tt"):
                            group_imdb_id = candidate_imdb

            is_series = any(SEASON_REGEX.search(str(asset["file_path"].stem)) for asset in group_assets) or bool(group_tvdb_id)
            is_collection = group_year is None and not is_series

            if is_series and cache_type == "movie":
                group_tmdb_id = None
                group_imdb_id = None

            if is_series:
                group_type = "show"
            elif cache_type == "collection":
                group_type = "collection"
            elif cache_type == "show":
                group_type = "show"
            elif cache_type == "movie":
                group_type = "movie"
            elif COLLECTION_REGEX.search(base_lower) or is_collection:
                group_type = "collection"
            else:
                group_type = "movie"

            normalized_group_title, normalized_group_year, normalized_group_type = ensure_title_year(
                title,
                group_year,
                group_type,
            )

            for asset in group_assets:
                if normalized_group_title:
                    asset["title"] = normalized_group_title
                if normalized_group_year is not None:
                    asset["year"] = normalized_group_year

                # If this asset carries a different TMDB ID than the group's consensus,
                # it's a distinct entity sharing the same title/year (e.g. a movie poster
                # alongside TV show files). Don't override its type or cross-contaminate
                # with the group's TVDB ID.
                _asset_tmdb = asset.get("tmdb_id") if isinstance(asset.get("tmdb_id"), int) else None
                _conflicts_with_group = (
                    _asset_tmdb is not None
                    and isinstance(group_tmdb_id, int)
                    and _asset_tmdb != group_tmdb_id
                )

                if not _conflicts_with_group:
                    asset["type"] = normalized_group_type
                    _group_has_resolving_id = (
                        isinstance(group_tmdb_id, int)
                        or isinstance(group_tvdb_id, int)
                        or (isinstance(group_imdb_id, str) and group_imdb_id.startswith("tt"))
                    )
                    if is_series or _group_has_resolving_id:
                        asset["type_is_inferred"] = False

                # Only propagate group IDs (tmdb/imdb) to assets that have no IDs of their
                # own when those assets are explicitly season/specials sub-items of a series.
                # A plain base-poster file (no season pattern) could be a different movie
                # with the same title/year — propagating would silently mis-identify it.
                # tvdb_id is series-specific and only present when the group is confirmed TV,
                # so propagating it is always safe unless this asset conflicts with the group.
                _asset_is_season = bool(SEASON_REGEX.search(str(asset["file_path"].stem)))
                if not isinstance(asset.get("tmdb_id"), int) and isinstance(group_tmdb_id, int):
                    if _asset_is_season:
                        asset["tmdb_id"] = group_tmdb_id
                if not isinstance(asset.get("tvdb_id"), int) and isinstance(group_tvdb_id, int):
                    if not _conflicts_with_group:
                        asset["tvdb_id"] = group_tvdb_id
                if not isinstance(asset.get("imdb_id"), str) and isinstance(group_imdb_id, str):
                    if _asset_is_season:
                        asset["imdb_id"] = group_imdb_id

                asset["has_id"] = bool(asset.get("tmdb_id") or asset.get("tvdb_id") or asset.get("imdb_id"))

        return assets

    def scan_files_in_flat_folder(self, source_dir: Path, only_filenames: set[str] | None = None) -> list[dict[str, Any]]:
        return self._scan_assets(source_dir, only_filenames=only_filenames)

    @staticmethod
    def _parse_asset_no_season_hint(file_path: Path, card: bool = False) -> dict[str, Any]:
        """Like _parse_asset but omits the season-suffix regex as a type hint.

        Used for asset drive files (logos, backgrounds) where filenames never carry
        season suffixes, so SEASON_REGEX would only produce false positives.
        Type detection relies solely on ID tags (tvdb → show) and TMDB lookup.
        An episode card (`card`) is a series' file whatever its tags say, and its episode suffix
        is no part of the title, so a show's cards share one title and resolve once.
        """
        stem = repair_year_parens(file_path.stem)
        if card:
            stem = CARD_SUFFIX_REGEX.sub("", stem).strip()
        lower_stem = stem.lower()

        tmdb_match = TMDB_ID_REGEX.search(lower_stem)
        tvdb_match = TVDB_ID_REGEX.search(lower_stem)
        imdb_match = IMDB_ID_REGEX.search(lower_stem)

        year_match = YEAR_REGEX.search(stem)
        year = int(year_match.group(1)) if year_match else None

        clean_title = re.sub(r"\{[^{}]*\}", "", stem)
        if COLLECTION_REGEX.search(lower_stem):
            if not YEAR_IN_COLLECTION_TITLE_REGEX.search(clean_title):
                clean_title = YEAR_REGEX.sub("", clean_title)
        else:
            clean_title = YEAR_REGEX.sub("", clean_title)
        # Strip " - logo" / " - background" subtype labels from the title
        clean_title = ASSET_SUBTYPE_SUFFIX_REGEX.sub("", clean_title).strip()

        # No SEASON_REGEX hint — only a TVDB tag marks the file as a series, or its being a card
        is_series = bool(tvdb_match) or card
        # A missing year is the only collection hint left, so an IMDb tag has to veto it:
        # TMDB collections carry no IMDb id, so {imdb-tt…} means a movie/series whose filename
        # simply lost its (YYYY) — otherwise it lands on the collection tab and gets renamed as one.
        is_collection = year is None and not is_series and not imdb_match

        if not card and (COLLECTION_REGEX.search(lower_stem) or is_collection):
            asset_type = "collection"
            type_is_inferred = False
        elif is_series:
            asset_type = "show"
            type_is_inferred = False
        else:
            asset_type = "movie"
            # A tmdb tag proves nothing about namespace (movie and TV ids share numbers),
            # so it must NOT lock the type — only an imdb tag corroborates identity here.
            type_is_inferred = not bool(imdb_match)

        has_id = bool(tmdb_match or tvdb_match or imdb_match)
        normalized_title, normalized_year, normalized_type = ensure_title_year(clean_title or stem, year, asset_type)

        return {
            "file_path": file_path,
            "title": normalized_title,
            "year": normalized_year,
            "type": normalized_type,
            "type_is_inferred": type_is_inferred,
            "tmdb_id": int(tmdb_match.group(1)) if tmdb_match else None,
            "tvdb_id": int(tvdb_match.group(1)) if tvdb_match else None,
            "imdb_id": imdb_match.group(1) if imdb_match else None,
            "has_id": has_id,
        }

    def _scan_assets_for_asset_drive(self, source_dir: Path, only_filenames: set[str] | None = None, cards: bool = False) -> list[dict[str, Any]]:
        """Scan a flat directory with asset-drive matching rules (no season-suffix hints).

        Applies cache hints per file for ID enrichment but skips season grouping
        entirely — each file is an independent logo or background for a single title.
        With `cards` the folder holds episode cards: a file naming no episode is left out.
        """
        assets: list[dict[str, Any]] = []

        for entry in self._flat_source_images(source_dir, only_filenames):
            if cards and not CARD_SUFFIX_REGEX.search(repair_year_parens(entry.stem)):
                log_debug(LogTags.IDARR, f"Skipping '{entry.name}' in cards/: its name ends with no episode (S01E01)", file=entry.name)
                continue
            assets.append(self._parse_asset_no_season_hint(entry, card=cards))

        if only_filenames is None:
            cache_rows = self._load_all_cache_rows("index build")
        else:
            cache_rows = self._load_cache_rows_for_selected(assets, {}, only_filenames)
        filename_cache_index = self._load_cache_filename_index(rows=cache_rows)
        group_cache_hints = self._load_group_cache_hints(rows=cache_rows)
        tracked_now = self._current_tracked_filenames(cache_rows)
        for asset in assets:
            asset["_previously_tracked"] = str(asset["file_path"].name).strip().lower() in tracked_now

        for asset in assets:
            title = str(asset.get("title") or "")
            year = asset.get("year")
            normalized_title = self._normalize_with_aliases(title)
            asset_tmdb_id = asset.get("tmdb_id") if isinstance(asset.get("tmdb_id"), int) else None
            asset_tvdb_id = asset.get("tvdb_id") if isinstance(asset.get("tvdb_id"), int) else None
            asset_imdb_id = asset.get("imdb_id") if isinstance(asset.get("imdb_id"), str) else None
            cache_type: str | None = None

            cache_hint: dict[str, Any] | None = None
            # Intrinsic media type from the filename only (pre-cache), used to reject
            # cross-type by_tmdb collisions.
            if isinstance(asset_tvdb_id, int):
                file_intrinsic_type: str | None = "show"
            elif COLLECTION_REGEX.search(str(asset.get("title") or "").lower()):
                file_intrinsic_type = "collection"
            else:
                # A year proves nothing about namespace for artwork — TV artwork carries
                # (YYYY) too. Unknown, so the cross-type hint guard can't be satisfied
                # by a guessed "movie".
                file_intrinsic_type = None
            if isinstance(asset_tmdb_id, int):
                tmdb_candidates = group_cache_hints.get("by_tmdb", {}).get(asset_tmdb_id, [])
                if isinstance(tmdb_candidates, list) and tmdb_candidates:
                    best_hint: dict[str, Any] | None = None
                    best_rank = -1
                    for candidate in tmdb_candidates:
                        if not isinstance(candidate, dict):
                            continue
                        if not self._by_tmdb_hint_is_compatible(
                            candidate, file_type=file_intrinsic_type, normalized_title=normalized_title,
                            year=year if isinstance(year, int) else None,
                        ):
                            continue
                        candidate_title = str(candidate.get("normalized_title") or "")
                        candidate_year = candidate.get("year") if isinstance(candidate.get("year"), int) else None
                        exact_title = bool(candidate_title and candidate_title == normalized_title)
                        exact_year = bool(isinstance(year, int) and isinstance(candidate_year, int) and year == candidate_year)
                        rank = int(candidate.get("_rank") or 0)
                        if exact_title and exact_year:
                            rank += 100
                        elif exact_title:
                            rank += 50
                        if rank > best_rank:
                            best_rank = rank
                            best_hint = candidate
                    cache_hint = best_hint

            if not cache_hint:
                hint_key = f"{normalized_title}::{year if isinstance(year, int) else ''}"
                candidate_hint = group_cache_hints.get("by_title_year", {}).get(hint_key)
                if candidate_hint is not None:
                    hint_tmdb = int(candidate_hint["tmdb_id"]) if isinstance(candidate_hint.get("tmdb_id"), int) else None
                    if asset_tmdb_id is None or hint_tmdb is None or asset_tmdb_id == hint_tmdb:
                        cache_hint = candidate_hint

            if cache_hint:
                cache_type = self._normalize_asset_type(str(cache_hint.get("asset_type") or ""))
                if asset_tmdb_id is None and isinstance(cache_hint.get("tmdb_id"), int):
                    asset_tmdb_id = int(cache_hint["tmdb_id"])
                if asset_tvdb_id is None and isinstance(cache_hint.get("tvdb_id"), int):
                    asset_tvdb_id = int(cache_hint["tvdb_id"])
                if asset_imdb_id is None and isinstance(cache_hint.get("imdb_id"), str):
                    candidate_imdb = str(cache_hint["imdb_id"])
                    if candidate_imdb.startswith("tt"):
                        asset_imdb_id = candidate_imdb

            _indexed_hit = False
            if asset_tmdb_id is None or asset_tvdb_id is None or asset_imdb_id is None:
                file_name_key = str(asset["file_path"].name).strip().lower()
                indexed = filename_cache_index.get(file_name_key)
                if indexed:
                    _indexed_hit = True
                    cache_type = cache_type or self._normalize_asset_type(str(indexed.get("asset_type") or ""))
                    if asset_tmdb_id is None and isinstance(indexed.get("tmdb_id"), int):
                        asset_tmdb_id = int(indexed["tmdb_id"])
                    if asset_tvdb_id is None and isinstance(indexed.get("tvdb_id"), int):
                        asset_tvdb_id = int(indexed["tvdb_id"])
                    if asset_imdb_id is None and isinstance(indexed.get("imdb_id"), str):
                        candidate_imdb = str(indexed["imdb_id"])
                        if candidate_imdb.startswith("tt"):
                            asset_imdb_id = candidate_imdb

            # Re-determine type using enriched IDs (no season regex); a card is always its show's
            is_series = bool(asset_tvdb_id) or cards
            is_collection = year is None and not is_series

            if is_series:
                resolved_type = "show"
            elif cache_type == "collection":
                resolved_type = "collection"
            elif cache_type == "show":
                resolved_type = "show"
            elif cache_type == "movie":
                resolved_type = "movie"
            elif COLLECTION_REGEX.search(str(asset.get("title") or "").lower()) or is_collection:
                resolved_type = "collection"
            else:
                resolved_type = "movie"

            asset["type"] = resolved_type
            # A bare tmdb id from the filename does NOT prove the namespace — keep the type
            # inferred (so the dual-endpoint search still runs) unless tvdb/imdb or a
            # corroborated cache row (hint or filename-keyed) backs the id.
            _namespace_proven = (
                is_series
                or (isinstance(asset_imdb_id, str) and asset_imdb_id.startswith("tt"))
                or (isinstance(asset_tmdb_id, int) and (cache_hint is not None or _indexed_hit))
            )
            if _namespace_proven:
                asset["type_is_inferred"] = False
            if isinstance(asset_tmdb_id, int):
                asset["tmdb_id"] = asset_tmdb_id
            if isinstance(asset_tvdb_id, int):
                asset["tvdb_id"] = asset_tvdb_id
            if isinstance(asset_imdb_id, str):
                asset["imdb_id"] = asset_imdb_id
            asset["has_id"] = bool(asset.get("tmdb_id") or asset.get("tvdb_id") or asset.get("imdb_id"))

        return assets

    def scan_asset_drive_subfolders(self, source_dir: Path, only_filenames: set[str] | None = None) -> list[dict[str, Any]]:
        """Scan logos/, backgrounds/, squareart/ and cards/ subfolders of an asset drive.

        Each returned asset dict includes an ``asset_subtype`` key set to
        ``"logo"``, ``"background"``, ``"squareart"`` or ``"card"`` based on which subfolder
        the file came from.
        """
        assets: list[dict[str, Any]] = []
        for subtype, subfolder_name in [("logo", "logos"), ("background", "backgrounds"), ("squareart", "squareart"), ("card", "cards")]:
            subfolder = source_dir / subfolder_name
            if not subfolder.exists() or not subfolder.is_dir():
                # Cards are optional: a folder without them is the usual case and says nothing.
                (log_debug if subtype == "card" else log_info)(
                    LogTags.IDARR,
                    f"Asset drive subfolder '{subfolder_name}' not found, skipping",
                    path=str(subfolder),
                )
                continue
            subfolder_assets = self._scan_assets_for_asset_drive(subfolder, only_filenames=only_filenames, cards=subtype == "card")
            for asset in subfolder_assets:
                asset["asset_subtype"] = subtype
            assets.extend(subfolder_assets)
            log_info(
                LogTags.IDARR,
                f"Asset drive: scanned {len(subfolder_assets)} {subtype}(s)",
                path=str(subfolder),
            )
        return assets

    def _load_cache_rows_for_selected(
        self,
        assets: list[dict[str, Any]],
        grouped_indexes: dict[str, list[int]],
        selected_filenames: set[str],
    ) -> list[IdarrAssetCache]:
        """Targeted cache fetch for single-item runs: only rows that could hint the selected
        files (same title/ids, or holding one of their filenames) instead of parsing every
        cached payload in the scope."""
        wanted_titles: set[str] = set()
        wanted_tmdb: set[int] = set()
        wanted_tvdb: set[int] = set()
        wanted_imdb: set[str] = set()

        def _collect(title: Any, tmdb_id: Any, tvdb_id: Any, imdb_id: Any) -> None:
            normalized = self._normalize_with_aliases(str(title or "").strip())
            if normalized:
                wanted_titles.add(normalized)
            if isinstance(tmdb_id, int):
                wanted_tmdb.add(tmdb_id)
            if isinstance(tvdb_id, int):
                wanted_tvdb.add(tvdb_id)
            if isinstance(imdb_id, str) and imdb_id.strip():
                wanted_imdb.add(imdb_id.strip().lower())

        for asset in assets:
            _collect(asset.get("title"), asset.get("tmdb_id"), asset.get("tvdb_id"), asset.get("imdb_id"))
        # Group hints are looked up under the group's parsed title, which can differ from a
        # member file's own title (e.g. season posters), so collect those keys too.
        for indexes in grouped_indexes.values():
            parsed_group = self.parse_file_group([assets[index] for index in indexes])
            _collect(parsed_group.get("title"), parsed_group.get("tmdb_id"), parsed_group.get("tvdb_id"), parsed_group.get("imdb_id"))

        try:
            wanted_keys: set[str] = set()
            projection = self._cache_query().with_entities(
                IdarrAssetCache.asset_key,
                IdarrAssetCache.title,
                IdarrAssetCache.tmdb_id,
                IdarrAssetCache.tvdb_id,
                IdarrAssetCache.imdb_id,
            ).all()
            for asset_key, title, tmdb_id, tvdb_id, imdb_id in projection:
                if (
                    (isinstance(tmdb_id, int) and tmdb_id in wanted_tmdb)
                    or (isinstance(tvdb_id, int) and tvdb_id in wanted_tvdb)
                    or (isinstance(imdb_id, str) and imdb_id.strip().lower() in wanted_imdb)
                    or self._normalize_with_aliases(str(title or "").strip()) in wanted_titles
                ):
                    wanted_keys.add(str(asset_key))

            clauses = []
            if wanted_keys:
                clauses.append(IdarrAssetCache.asset_key.in_(sorted(wanted_keys)))
            for name in selected_filenames:
                escaped = name.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
                clauses.append(IdarrAssetCache.payload_json.like(f"%{escaped}%", escape="\\"))
            if not clauses:
                return []
            rows = self._cache_query().filter(or_(*clauses)).all()
            log_info(
                LogTags.IDARR,
                f"Targeted cache lookup: loaded {len(rows)} relevant row(s) of {len(projection)} in scope",
                loaded_rows=len(rows),
                scope_rows=len(projection),
            )
            return rows
        except Exception as exc:
            log_warning(LogTags.IDARR, f"Targeted cache fetch failed, falling back to full load: {exc}")
            return self._load_all_cache_rows("index build")

    def _load_cache_filename_index(self, rows: list | None = None) -> dict[str, dict[str, Any]]:
        index: dict[str, dict[str, Any]] = {}
        if rows is None:
            rows = self._load_all_cache_rows("filename index")
        if not rows:
            return index

        for row in rows:
            payload: dict[str, Any] = {}
            if isinstance(row.payload_json, str) and row.payload_json.strip():
                try:
                    parsed = json.loads(row.payload_json)
                    if isinstance(parsed, dict):
                        payload = parsed
                except Exception:
                    payload = {}

            # Index only current_filenames — a past (renamed-away) name isn't an identity, so a
            # re-dropped dirty file can't inherit an old item's id.
            file_names: list[str] = []
            current_filenames = payload.get("current_filenames")
            if isinstance(current_filenames, list):
                file_names.extend([str(value) for value in current_filenames if isinstance(value, str)])

            candidate = {
                "asset_type": str(row.asset_type or "").strip().lower(),
                "tmdb_id": row.tmdb_id if isinstance(row.tmdb_id, int) else None,
                "tvdb_id": row.tvdb_id if isinstance(row.tvdb_id, int) else None,
                "imdb_id": str(row.imdb_id) if isinstance(row.imdb_id, str) else None,
            }
            candidate_rank = sum(1 for key in ID_FIELDS if candidate.get(key))

            for file_name in file_names:
                file_key = Path(file_name).name.strip().lower()
                if not file_key:
                    continue

                existing = index.get(file_key)
                if not existing:
                    index[file_key] = candidate
                    continue

                existing_rank = sum(1 for key in ID_FIELDS if existing.get(key))
                if candidate_rank > existing_rank:
                    index[file_key] = candidate

        return index

    @staticmethod
    def _current_tracked_filenames(rows: list) -> set[str]:
        """Lowercased set of currently-tracked filenames (current_filenames only) — tells "old"
        (already tracked) from "new" this scan."""
        tracked: set[str] = set()
        for row in rows or []:
            if not (isinstance(row.payload_json, str) and row.payload_json.strip()):
                continue
            try:
                payload = json.loads(row.payload_json)
            except Exception:
                continue
            if not isinstance(payload, dict):
                continue
            for name in payload.get("current_filenames") or []:
                if isinstance(name, str) and name.strip():
                    tracked.add(Path(name).name.strip().lower())
        return tracked

    def _load_group_cache_hints(self, rows: list | None = None) -> dict[str, dict[Any, Any]]:
        by_tmdb: dict[int, list[dict[str, Any]]] = {}
        by_title_year: dict[str, dict[str, Any]] = {}
        if rows is None:
            rows = self._load_all_cache_rows("group hints")
        if not rows:
            return {"by_tmdb": by_tmdb, "by_title_year": by_title_year}

        for row in rows:
            normalized_type = self._normalize_asset_type(str(row.asset_type or ""))
            candidate = {
                "asset_type": normalized_type,
                "tmdb_id": row.tmdb_id if isinstance(row.tmdb_id, int) else None,
                "tvdb_id": row.tvdb_id if isinstance(row.tvdb_id, int) else None,
                "imdb_id": str(row.imdb_id) if isinstance(row.imdb_id, str) else None,
                "normalized_title": self._normalize_with_aliases(str(row.title or "").strip()),
                "year": row.year if isinstance(row.year, int) else None,
            }
            rank = sum(1 for key in ID_FIELDS if candidate.get(key))
            candidate["_rank"] = rank

            if isinstance(candidate.get("tmdb_id"), int):
                tmdb_id = int(candidate["tmdb_id"])
                by_tmdb.setdefault(tmdb_id, []).append(candidate)

            normalized_title = str(candidate.get("normalized_title") or "")
            if normalized_title:
                title_year_key = f"{normalized_title}::{row.year if isinstance(row.year, int) else ''}"
                existing_title_year = by_title_year.get(title_year_key)
                existing_rank = sum(
                    1 for key in ID_FIELDS if existing_title_year and existing_title_year.get(key)
                )
                if not existing_title_year or rank > existing_rank:
                    by_title_year[title_year_key] = candidate

        return {"by_tmdb": by_tmdb, "by_title_year": by_title_year}

    @staticmethod
    def _by_tmdb_hint_is_compatible(
        candidate: dict[str, Any],
        *,
        file_type: str | None,
        normalized_title: str,
        year: int | None = None,
    ) -> bool:
        """Reject a same-tmdb cache hint that is a cross-media-type collision.

        TMDB ids are unique only within a media type: movie 2122 ("The Whole Ten
        Yards") and tv 2122 ("King of the Hill") are different entities. Accept when
        the candidate's type matches the file's intrinsic type, or its title matches
        (covers a genuine same-entity row whose type the filename can't establish).
        A nominal type agreement can itself be a guess (type-less artwork), so a title
        mismatch with disagreeing known years still rejects — the year is the only
        namespace tiebreak such files carry.
        """
        cand_title = str(candidate.get("normalized_title") or "")
        title_agrees = bool(cand_title and cand_title == normalized_title)
        cand_type = IdarrRunner._normalize_asset_type(str(candidate.get("asset_type") or ""))
        if file_type and cand_type and cand_type != file_type:
            return title_agrees
        cand_year = candidate.get("year") if isinstance(candidate.get("year"), int) else None
        if not title_agrees and isinstance(year, int) and isinstance(cand_year, int) and year != cand_year:
            return False
        return True

    @staticmethod
    def _classify_search_match(
        *,
        candidate: dict[str, Any],
        title: str,
        year: int | None,
    ) -> dict[str, Any]:
        embedded = candidate.get("_idarr_match")
        if isinstance(embedded, dict):
            return {
                "confidence": str(embedded.get("confidence") or "unknown"),
                "reason": str(embedded.get("reason") or "rank_fallback"),
                "score": int(embedded.get("score") or 0),
                "candidate_title": str(embedded.get("candidate_title") or candidate.get("title") or candidate.get("name") or "").strip(),
                "candidate_year": embedded.get("candidate_year") if isinstance(embedded.get("candidate_year"), int) else None,
            }

        candidate_title = str(candidate.get("title") or candidate.get("name") or "").strip()
        candidate_year_value = candidate.get("release_date") or candidate.get("first_air_date")
        candidate_year = int(candidate_year_value[:4]) if isinstance(candidate_year_value, str) and candidate_year_value[:4].isdigit() else None

        requested_normalized = IdarrRunner._normalize_with_aliases(title)
        candidate_normalized = IdarrRunner._normalize_with_aliases(candidate_title)
        exact_title = bool(requested_normalized and candidate_normalized and requested_normalized == candidate_normalized)
        title_close = bool(
            requested_normalized
            and candidate_normalized
            and (requested_normalized in candidate_normalized or candidate_normalized in requested_normalized)
        )
        year_match = bool(isinstance(year, int) and isinstance(candidate_year, int) and year == candidate_year)
        year_close = bool(
            isinstance(year, int)
            and isinstance(candidate_year, int)
            and abs(year - candidate_year) <= 1
        )

        score = 0
        reason = "rank_fallback"
        confidence = "low"

        if exact_title and year_match:
            score = 95
            reason = "exact"
            confidence = "high"
        elif exact_title and (not isinstance(year, int) or year_close):
            score = 82
            reason = "exact"
            confidence = "high"
        elif exact_title:
            score = 68
            reason = "exact_year_mismatch"
            confidence = "medium"
        elif title_close and year_match:
            score = 74
            reason = "close_title_year"
            confidence = "medium"
        elif title_close:
            score = 62
            reason = "close_title"
            confidence = "medium"
        elif year_match:
            score = 50
            reason = "year_match_only"
            confidence = "low"

        return {
            "confidence": confidence,
            "reason": reason,
            "score": score,
            "candidate_title": candidate_title,
            "candidate_year": candidate_year,
        }

    @staticmethod
    def _is_low_confidence_alternate_match(
        *,
        match_reason: str,
        match_confidence: str,
        match_score: int,
    ) -> bool:
        alternate_reasons = {
            "alternate_title",
            "alternate_transform",
            "fuzzy_alternate",
            "fuzzy_alternate_transform",
            "exact_year_mismatch",
            "exact_year_mismatch_transform",
            "original_title_year_mismatch",
            "original_title_year_mismatch_transform",
        }
        normalized_reason = str(match_reason or "").strip().lower()
        if normalized_reason not in alternate_reasons:
            return False

        normalized_confidence = str(match_confidence or "").strip().lower()
        if normalized_confidence in {"low", "unknown"}:
            return True

        return int(match_score or 0) < 88

    @staticmethod
    def _candidate_year(candidate: dict[str, Any]) -> int | None:
        value = candidate.get("release_date") or candidate.get("first_air_date")
        if isinstance(value, str) and len(value) >= 4 and value[:4].isdigit():
            return int(value[:4])
        return None

    @classmethod
    def _match_tmdb_candidate_by_id(
        cls,
        *,
        candidates: list[dict[str, Any]],
        tmdb_id: int | None,
        tvdb_id: int | None,
        imdb_id: str | None,
    ) -> dict[str, Any] | None:
        for candidate in candidates:
            if not isinstance(candidate, dict):
                continue
            if isinstance(tmdb_id, int) and isinstance(candidate.get("id"), int) and int(candidate.get("id")) == tmdb_id:
                return candidate
            if isinstance(tvdb_id, int) and isinstance(candidate.get("tvdb_id"), int) and int(candidate.get("tvdb_id")) == tvdb_id:
                return candidate
            if isinstance(imdb_id, str) and imdb_id.strip() and str(candidate.get("imdb_id") or "").strip() == imdb_id.strip():
                return candidate
        return None

    @classmethod
    def _exact_tmdb_title_year_match(
        cls,
        *,
        candidates: list[dict[str, Any]],
        title: str,
        year: int | None,
    ) -> dict[str, Any] | None:
        requested = cls._normalize_with_aliases(title)
        if not requested:
            return None
        for candidate in candidates:
            if not isinstance(candidate, dict):
                continue
            candidate_title = str(candidate.get("title") or candidate.get("name") or "")
            if cls._normalize_with_aliases(candidate_title) != requested:
                continue
            candidate_year = cls._candidate_year(candidate)
            if isinstance(year, int) and isinstance(candidate_year, int) and candidate_year == year:
                return candidate
        return None

    @classmethod
    def _tmdb_match_by_original_title(
        cls,
        *,
        candidates: list[dict[str, Any]],
        title: str,
        year: int | None = None,
    ) -> dict[str, Any] | None:
        requested = cls._normalize_with_aliases(title)
        if not requested:
            return None
        for candidate in candidates:
            if not isinstance(candidate, dict):
                continue
            original_title = str(candidate.get("original_title") or candidate.get("original_name") or "")
            if not original_title or cls._normalize_with_aliases(original_title) != requested:
                continue
            if isinstance(year, int):
                candidate_year = cls._candidate_year(candidate)
                if isinstance(candidate_year, int) and abs(candidate_year - year) > 1:
                    continue
            return candidate
        return None

    @classmethod
    def _tmdb_match_by_alternate_title(
        cls,
        *,
        candidates: list[dict[str, Any]],
        title: str,
    ) -> dict[str, Any] | None:
        requested = cls._normalize_with_aliases(title)
        if not requested:
            return None

        for candidate in candidates:
            if not isinstance(candidate, dict):
                continue
            alternate_titles = candidate.get("alternative_titles")
            if not isinstance(alternate_titles, list):
                continue

            for alt in alternate_titles:
                alt_title = alt.get("title") if isinstance(alt, dict) else str(alt or "")
                if alt_title and cls._normalize_with_aliases(str(alt_title)) == requested:
                    return candidate

        return None

    @classmethod
    def _tmdb_fuzzy_year_diff_single_match(
        cls,
        *,
        candidates: list[dict[str, Any]],
        title: str,
        year: int | None,
    ) -> dict[str, Any] | None:
        if len(candidates) != 1 or not isinstance(year, int):
            return None

        candidate = candidates[0]
        if not isinstance(candidate, dict):
            return None

        candidate_title = str(candidate.get("title") or candidate.get("name") or "")
        requested_norm = cls._normalize_with_aliases(title)
        candidate_norm = cls._normalize_with_aliases(candidate_title)
        if not requested_norm or not candidate_norm:
            return None

        ratio = SequenceMatcher(None, requested_norm, candidate_norm).ratio()
        jaccard = cls._word_jaccard(requested_norm, candidate_norm)
        candidate_year = cls._candidate_year(candidate)

        if not isinstance(candidate_year, int):
            return None
        if abs(candidate_year - year) > 2:
            return None
        if ratio < 0.90 or jaccard < 0.85:
            return None

        return candidate

    @classmethod
    def _tmdb_fuzzy_alternate_title_match(
        cls,
        *,
        candidates: list[dict[str, Any]],
        title: str,
        year: int | None = None,
    ) -> dict[str, Any] | None:
        requested_norm = cls._normalize_with_aliases(title)
        if not requested_norm:
            return None

        for candidate in candidates:
            if not isinstance(candidate, dict):
                continue

            candidate_year = cls._candidate_year(candidate)
            year_ok = (year is None and candidate_year is None) or (
                isinstance(year, int) and isinstance(candidate_year, int)
            )
            if not year_ok:
                continue

            alternate_titles = candidate.get("alternative_titles")
            if not isinstance(alternate_titles, list):
                continue

            for alt in alternate_titles:
                alt_title = alt.get("title") if isinstance(alt, dict) else str(alt or "")
                alt_norm = cls._normalize_with_aliases(str(alt_title or ""))
                if not alt_norm:
                    continue

                ratio = SequenceMatcher(None, requested_norm, alt_norm).ratio()
                jaccard = cls._word_jaccard(requested_norm, alt_norm)
                if ratio >= 0.90 and jaccard >= 0.85:
                    return candidate

        return None

    @staticmethod
    def _word_jaccard(left: str, right: str) -> float:
        left_words = set(re.findall(r"\w+", left.lower()))
        right_words = set(re.findall(r"\w+", right.lower()))
        if not left_words or not right_words:
            return 0.0
        intersection = left_words & right_words
        union = left_words | right_words
        return len(intersection) / len(union)

    @classmethod
    def _rank_tmdb_candidates(
        cls,
        *,
        title: str,
        year: int | None,
        candidates: list[dict[str, Any]],
        query_title: str,
    ) -> list[dict[str, Any]]:
        requested_norm = cls._normalize_with_aliases(title)
        query_norm = cls._normalize_with_aliases(query_title)
        scored: list[dict[str, Any]] = []

        for candidate in candidates:
            if not isinstance(candidate, dict):
                continue

            candidate_title = str(candidate.get("title") or candidate.get("name") or "").strip()
            candidate_norms = [
                cls._normalize_with_aliases(candidate_title),
                cls._normalize_with_aliases(str(candidate.get("original_title") or "")),
                cls._normalize_with_aliases(str(candidate.get("original_name") or "")),
            ]
            candidate_norms = [value for value in candidate_norms if value]
            if not candidate_norms:
                continue

            candidate_year = cls._candidate_year(candidate)

            year_ok = (year is None and candidate_year is None) or (
                isinstance(year, int) and isinstance(candidate_year, int)
            )
            if not year_ok:
                continue

            ratio = max(
                (SequenceMatcher(None, requested_norm, candidate_norm).ratio() for candidate_norm in candidate_norms),
                default=0.0,
            ) if requested_norm else 0.0
            jaccard = max(
                (cls._word_jaccard(requested_norm, candidate_norm) for candidate_norm in candidate_norms),
                default=0.0,
            ) if requested_norm else 0.0
            query_ratio = max(
                (SequenceMatcher(None, query_norm, candidate_norm).ratio() for candidate_norm in candidate_norms),
                default=0.0,
            ) if query_norm else 0.0

            primary_norm = candidate_norms[0]
            exact_title = bool(requested_norm and any(requested_norm == candidate_norm for candidate_norm in candidate_norms))
            exact_primary = bool(requested_norm and primary_norm and requested_norm == primary_norm)
            year_match = bool(isinstance(year, int) and isinstance(candidate_year, int) and year == candidate_year)
            year_close = bool(
                isinstance(year, int)
                and isinstance(candidate_year, int)
                and abs(year - candidate_year) <= 1
            )

            score = 0
            score += int(max(ratio, query_ratio) * 60)
            score += int(jaccard * 20)
            if exact_title:
                score += 15
            if year_match:
                score += 20
            elif year_close:
                score += 10
            elif isinstance(year, int) and isinstance(candidate_year, int):
                # Penalise large year gaps so wrong-year candidates rank lower
                year_gap = abs(year - candidate_year)
                score -= min(year_gap * 4, 20)

            if exact_title and year_match:
                reason = "exact" if exact_primary else "original_title"
                confidence = "high"
            elif exact_title and not isinstance(year, int):
                # No year in filename — title match alone is high confidence
                reason = "exact" if exact_primary else "original_title"
                confidence = "high"
            elif exact_title and year_close:
                # Year off by ±1 — medium so an exact-year match of the other
                # type wins in the dual-search rather than triggering ambiguity
                reason = "exact" if exact_primary else "original_title"
                confidence = "medium"
            elif exact_title:
                # Year is known and differs by > 1 — downgrade so it goes to pending review
                reason = "exact_year_mismatch" if exact_primary else "original_title_year_mismatch"
                confidence = "medium"
            elif ratio >= 0.90 and (year_match or year_close):
                reason = "fuzzy_title_year"
                confidence = "medium"
            elif ratio >= 0.90:
                reason = "fuzzy_title"
                confidence = "medium"
            elif jaccard >= 0.75 and (year_match or year_close):
                reason = "token_overlap_year"
                confidence = "medium"
            elif year_match:
                reason = "year_match_only"
                confidence = "low"
            else:
                reason = "rank_fallback"
                confidence = "low"

            scored.append(
                {
                    "candidate": candidate,
                    "score": score,
                    "reason": reason,
                    "confidence": confidence,
                    "candidate_title": candidate_title,
                    "candidate_year": candidate_year,
                    "ratio": ratio,
                }
            )

        scored.sort(key=lambda item: (int(item.get("score") or 0), float(item.get("ratio") or 0.0)), reverse=True)
        return scored

    @staticmethod
    def _query_transformations(title: str) -> list[str]:
        variants = [str(title or "").strip()]
        raw = variants[0]
        if not raw:
            return []

        variants.append(re.sub(r"\((?:NL|FR|US|UK|CA|DE|ES|IT|JP|RU|KR|BR|PL|SE|NO|DK|FI|CN|IN|AU|NZ|IE|PT|MX|TR)\)", "", raw, flags=re.IGNORECASE).strip())
        variants.append(raw.replace("_", " "))
        variants.append(raw.replace("-", " "))
        variants.append(raw.replace("_", ":"))
        variants.append(raw.replace("-", ":"))
        variants.append(raw.replace("-", "\\"))
        variants.append(raw.replace("+", "\\"))
        variants.append(raw.replace("+", "/"))
        variants.append(unicodedata.normalize("NFKD", raw).encode("ASCII", "ignore").decode())

        deduped: list[str] = []
        seen: set[str] = set()
        for item in variants:
            normalized = " ".join(str(item or "").split()).strip()
            if not normalized:
                continue
            key = normalized.lower()
            if key in seen:
                continue
            seen.add(key)
            deduped.append(normalized)
        return deduped[:10]

    @classmethod
    def _tmdb_note_success(cls) -> None:
        with cls._tmdb_failure_lock:
            cls._tmdb_consecutive_failures = 0

    @classmethod
    def _tmdb_note_failure(cls, reason: str) -> None:
        with cls._tmdb_failure_lock:
            cls._tmdb_consecutive_failures += 1
            cls._tmdb_last_failure_reason = reason

    @classmethod
    @sleep_and_notify
    def _tmdb_get_json(
        cls,
        *,
        path: str,
        api_key: str,
        params: dict[str, Any] | None = None,
        allow_404: bool = False,
    ) -> dict[str, Any] | None:
        query_params: dict[str, Any] = dict(params or {})
        query_params["api_key"] = api_key

        try:
            payload = tmdb.read(path, query_params, timeout=20, retry=tmdb.RETRY_IN_A_RUN)
        except tmdb.TmdbError as err:
            if allow_404 and err.status == 404:
                cls._tmdb_note_success()  # TMDB responded — it's up
                return None
            if err.status == 429:
                # Still busy after the tries: the wrapper waits as long as TMDB asks and starts over
                raise RateLimitException(1.0 if err.retry_after is None else err.retry_after)
            if isinstance(err.__cause__, (requests.exceptions.Timeout, requests.exceptions.ConnectionError)):
                # Transport-level outage: a hard failure once the tries are used up
                cls._tmdb_note_failure(
                    "TMDB timed out" if isinstance(err.__cause__, requests.exceptions.Timeout)
                    else "couldn't reach TMDB (network/DNS)"
                )
            elif isinstance(err.__cause__, requests.HTTPError):
                cls._tmdb_note_failure(f"TMDB returned HTTP {err.status}")
            raise
        cls._tmdb_note_success()
        return payload if isinstance(payload, dict) else {}

    @staticmethod
    def _tmdb_search(
        *,
        api_key: str,
        title: str,
        asset_type: str,
        year: int | None,
        tmdb_id: int | None = None,
        tvdb_id: int | None = None,
        imdb_id: str | None = None,
    ) -> tuple[dict[str, Any] | None, str | None]:
        endpoint = TITLE_TMDB_TYPES.get(asset_type, "movie")

        best_match: dict[str, Any] | None = None
        best_meta: dict[str, Any] | None = None

        def _fetch_variant(query_title: str) -> dict[str, Any]:
            path, asked = tmdb.search_request(endpoint, query_title, year if isinstance(year, int) else None, include_adult=False)
            return IdarrRunner._tmdb_get_json(path=path, api_key=api_key, params={"api_key": api_key, **asked}) or {}

        variants = IdarrRunner._query_transformations(title)
        # Most titles resolve on the first variant, so fetch that one alone — no threads, no
        # wasted calls. Only if it fails to settle it do we fetch the rest at once instead of
        # one-at-a-time. Evaluation below still walks variants in order, so the winner is
        # identical either way; we just overlap the waiting.
        pending: dict[int, Any] = {}
        pool: ThreadPoolExecutor | None = None
        try:
            for index, query_title in enumerate(variants):
                if index == 0:
                    payload = _fetch_variant(query_title)
                else:
                    if pool is None:
                        pool = ThreadPoolExecutor(max_workers=min(8, len(variants) - 1))
                        pending = {i: pool.submit(_fetch_variant, v) for i, v in enumerate(variants) if i > 0}
                    payload = pending[index].result()

                is_transformed_query = query_title != title
                if bool(app_settings.debug) and query_title != title:
                    log_info(LogTags.IDARR, f"🔁 Retrying TMDB search with transformed title: '{query_title}'")

                results = payload.get("results", []) if isinstance(payload, dict) else []
                if not isinstance(results, list) or not results:
                    continue

                dict_results = [candidate for candidate in results if isinstance(candidate, dict)]
                if not dict_results:
                    continue

                requested_normalized_title = IdarrRunner._normalize_with_aliases(title)
                # Only run the ambiguity guard when we have no ID to disambiguate with.
                # If tmdb_id / tvdb_id / imdb_id is already known the id_match path below
                # will pick the right candidate, so returning "ambiguous" here would
                # incorrectly block files that already have a TMDB ID embedded in their name.
                has_known_id = bool(tmdb_id or tvdb_id or imdb_id)
                exact_title_year_matches = 0
                for candidate in dict_results:
                    candidate_title = str(candidate.get("title") or candidate.get("name") or "")
                    if IdarrRunner._normalize_with_aliases(candidate_title) != requested_normalized_title:
                        continue
                    candidate_year = IdarrRunner._candidate_year(candidate)
                    if isinstance(year, int) and isinstance(candidate_year, int) and candidate_year == year:
                        exact_title_year_matches += 1
                        if exact_title_year_matches > 1 and not has_known_id:
                            return None, "ambiguous"

                id_match = IdarrRunner._match_tmdb_candidate_by_id(
                    candidates=dict_results,
                    tmdb_id=tmdb_id,
                    tvdb_id=tvdb_id,
                    imdb_id=imdb_id,
                )
                if id_match:
                    selected = dict(id_match)
                    reason_label = "id_transform" if is_transformed_query else "id"
                    selected["_idarr_match"] = {
                        "confidence": "high",
                        "reason": reason_label,
                        "score": 98,
                        "candidate_title": str(selected.get("title") or selected.get("name") or ""),
                        "candidate_year": IdarrRunner._candidate_year(selected),
                    }
                    return selected, reason_label

                exact_match = IdarrRunner._exact_tmdb_title_year_match(candidates=dict_results, title=title, year=year)
                if exact_match:
                    selected = dict(exact_match)
                    reason_label = "exact_transform" if is_transformed_query else "exact"
                    selected["_idarr_match"] = {
                        "confidence": "high",
                        "reason": reason_label,
                        "score": 95,
                        "candidate_title": str(selected.get("title") or selected.get("name") or ""),
                        "candidate_year": IdarrRunner._candidate_year(selected),
                    }
                    return selected, reason_label

                original_match = IdarrRunner._tmdb_match_by_original_title(candidates=dict_results, title=title, year=year)
                if original_match:
                    selected = dict(original_match)
                    reason_label = "original_transform" if is_transformed_query else "original_title"
                    _orig_candidate_year = IdarrRunner._candidate_year(selected)
                    # Exact year → high; year_close (±1 but not exact) → medium.
                    # A year-close original-title match is a weaker signal than a
                    # same-year primary-title match, so it should lose to one in the
                    # dual-search comparison (e.g. 2022 movie vs 2023 TV show).
                    _orig_year_exact = isinstance(year, int) and _orig_candidate_year == year
                    selected["_idarr_match"] = {
                        "confidence": "high" if _orig_year_exact else "medium",
                        "reason": reason_label,
                        "score": 90 if _orig_year_exact else 80,
                        "candidate_title": str(selected.get("title") or selected.get("name") or ""),
                        "candidate_year": _orig_candidate_year,
                    }
                    return selected, reason_label

                IdarrRunner._hydrate_missing_alternate_titles(
                    api_key=api_key,
                    asset_type=asset_type,
                    candidates=dict_results,
                )

                alternate_match = IdarrRunner._tmdb_match_by_alternate_title(candidates=dict_results, title=title)
                if alternate_match:
                    selected = dict(alternate_match)
                    reason_label = "alternate_transform" if is_transformed_query else "alternate_title"
                    selected["_idarr_match"] = {
                        "confidence": "medium",
                        "reason": reason_label,
                        "score": 86,
                        "candidate_title": str(selected.get("title") or selected.get("name") or ""),
                        "candidate_year": IdarrRunner._candidate_year(selected),
                    }
                    return selected, reason_label

                fuzzy_year_diff_match = IdarrRunner._tmdb_fuzzy_year_diff_single_match(
                    candidates=dict_results,
                    title=title,
                    year=year,
                )
                if fuzzy_year_diff_match:
                    selected = dict(fuzzy_year_diff_match)
                    reason_label = "fuzzy_transform" if is_transformed_query else "fuzzy_year_diff"
                    selected["_idarr_match"] = {
                        "confidence": "medium",
                        "reason": reason_label,
                        "score": 80,
                        "candidate_title": str(selected.get("title") or selected.get("name") or ""),
                        "candidate_year": IdarrRunner._candidate_year(selected),
                    }
                    return selected, reason_label

                fuzzy_alternate_match = IdarrRunner._tmdb_fuzzy_alternate_title_match(
                    candidates=dict_results,
                    title=title,
                    year=year,
                )
                if fuzzy_alternate_match:
                    selected = dict(fuzzy_alternate_match)
                    reason_label = "fuzzy_alternate_transform" if is_transformed_query else "fuzzy_alternate"
                    selected["_idarr_match"] = {
                        "confidence": "medium",
                        "reason": reason_label,
                        "score": 76,
                        "candidate_title": str(selected.get("title") or selected.get("name") or ""),
                        "candidate_year": IdarrRunner._candidate_year(selected),
                    }
                    return selected, reason_label

                ranked = IdarrRunner._rank_tmdb_candidates(
                    title=title,
                    year=year,
                    candidates=dict_results,
                    query_title=query_title,
                )
                if not ranked:
                    continue

                top = ranked[0]

                if int(top.get("score") or 0) < 45:
                    continue

                if not best_meta or int(top.get("score") or 0) > int(best_meta.get("score") or 0):
                    best_meta = top
                    best_match = dict(top.get("candidate") or {})

                if query_title == title and str(top.get("reason") or "") in {"exact", "original_title"} and int(top.get("score") or 0) >= 85:
                    best_meta = top
                    best_match = dict(top.get("candidate") or {})
                    break
        finally:
            if pool is not None:
                # We matched (or bailed) before reading every variant — drop the ones still queued.
                pool.shutdown(wait=False, cancel_futures=True)

        if not best_match or not best_meta:
            return None, None

        best_match["_idarr_match"] = {
            "confidence": str(best_meta.get("confidence") or "unknown"),
            "reason": str(best_meta.get("reason") or "rank_fallback"),
            "score": int(best_meta.get("score") or 0),
            "candidate_title": str(best_meta.get("candidate_title") or ""),
            "candidate_year": best_meta.get("candidate_year") if isinstance(best_meta.get("candidate_year"), int) else None,
        }
        return best_match, str(best_meta.get("reason") or "rank_fallback")



    @staticmethod
    def _tmdb_external_ids(*, api_key: str, tmdb_id: int, asset_type: str) -> dict[str, Any]:
        if asset_type not in LIBRARY_TYPES:
            return {}
        endpoint = TITLE_TMDB_TYPES[asset_type]

        payload = IdarrRunner._tmdb_get_json(
            path=tmdb.other_ids_path(endpoint, tmdb_id),
            api_key=api_key,
            params={},
        ) or {}
        return payload if isinstance(payload, dict) else {}

    @staticmethod
    def _tmdb_alternative_titles(*, api_key: str, tmdb_id: int, asset_type: str) -> list[dict[str, Any]]:
        if asset_type not in LIBRARY_TYPES:
            return []
        endpoint = TITLE_TMDB_TYPES[asset_type]

        payload = IdarrRunner._tmdb_get_json(
            path=f"/{endpoint}/{tmdb_id}/alternative_titles",
            api_key=api_key,
            params={},
            allow_404=True,
        ) or {}
        if not isinstance(payload, dict):
            return []

        entries = payload.get("titles") if endpoint == "movie" else payload.get("results")
        if not isinstance(entries, list):
            return []

        normalized: list[dict[str, Any]] = []
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            alt_title = str(entry.get("title") or "").strip()
            if not alt_title:
                continue
            normalized.append({"title": alt_title})
        return normalized

    @staticmethod
    def _hydrate_missing_alternate_titles(
        *,
        api_key: str,
        asset_type: str,
        candidates: list[dict[str, Any]],
        max_candidates: int = 5,
    ) -> None:
        if asset_type not in LIBRARY_TYPES:
            return

        hydrated = 0
        for candidate in candidates:
            if hydrated >= max_candidates:
                break
            if not isinstance(candidate, dict):
                continue

            existing = candidate.get("alternative_titles")
            if isinstance(existing, list) and existing:
                continue

            tmdb_id = candidate.get("id")
            if not isinstance(tmdb_id, int):
                continue

            alternates = IdarrRunner._tmdb_alternative_titles(
                api_key=api_key,
                tmdb_id=tmdb_id,
                asset_type=asset_type,
            )
            if alternates:
                candidate["alternative_titles"] = alternates
            hydrated += 1

    @staticmethod
    def _tmdb_verify_id(
        *,
        api_key: str,
        tmdb_id: int,
        asset_type: str,
        title: str,
        year: int | None = None,
        imdb_id: str | None = None,
        tvdb_id: int | None = None,
    ) -> tuple[dict[str, Any] | None, str | None, str | None]:
        """TMDB's record of this id when it is this title, with its type and a note. The title
        and year must fit. When they no longer do, the id still stands if TMDB lists for it an
        IMDb or TVDB id the asset has too (the note says "other_ids"): TMDB renames and re-dates
        titles. With no record the note says why: "title_mismatch" or "not_found"."""
        preferred = TITLE_TMDB_TYPES.get(asset_type)

        endpoint_order = [endpoint for endpoint in [preferred, *TMDB_TYPES] if endpoint]
        deduped_order: list[str] = []
        seen: set[str] = set()
        for endpoint in endpoint_order:
            if endpoint not in seen:
                deduped_order.append(endpoint)
                seen.add(endpoint)

        requested_norm = IdarrRunner._normalize_with_aliases(title)

        found_but_mismatch = False
        for endpoint in deduped_order:
            payload = IdarrRunner._tmdb_get_json(
                path=f"/{endpoint}/{tmdb_id}",
                api_key=api_key,
                params={},
                allow_404=True,
            )
            if not isinstance(payload, dict):
                continue

            # The ID exists on TMDB — any failure from here is a mismatch, not a 404.
            found_but_mismatch = True
            note = None

            candidate_title = str(payload.get("title") or payload.get("name") or "")
            if requested_norm and candidate_title:
                candidate_norm = IdarrRunner._normalize_with_aliases(candidate_title)
                # For collection verification, strip the trailing "collection" word from
                # both sides before comparing.  TMDB collection names inconsistently
                # include/omit the "Collection" suffix, but user filenames always need
                # it for idarr to detect them as collections.  Stripping both sides
                # gives a fair comparison regardless of which convention TMDB uses.
                if endpoint == "collection":
                    _strip_coll = re.compile(r"\bcollection\s*$", re.IGNORECASE)
                    compare_requested = _strip_coll.sub("", requested_norm).strip()
                    compare_candidate = _strip_coll.sub("", candidate_norm).strip()
                else:
                    compare_requested = requested_norm
                    compare_candidate = candidate_norm
                ratio = SequenceMatcher(None, compare_requested, compare_candidate).ratio() if compare_candidate else 0.0
                # Always enforce the threshold — when compare_candidate is empty the TMDB
                # title is fully non-ASCII (e.g. Chinese/Japanese).  ratio is 0.0 in that
                # case, which correctly triggers a mismatch rather than silently accepting
                # a completely wrong entry.
                fits = ratio >= 0.80
                if fits and isinstance(year, int):
                    candidate_year = IdarrRunner._candidate_year(payload)
                    fits = not (isinstance(candidate_year, int) and abs(candidate_year - year) > 1)
                if not fits:
                    if not IdarrRunner._lists_an_id_of(api_key=api_key, endpoint=endpoint, tmdb_id=tmdb_id, payload=payload, imdb_id=imdb_id, tvdb_id=tvdb_id):
                        continue
                    note = "other_ids"

            resolved_type = TMDB_TITLE_TYPES.get(endpoint)
            return payload, resolved_type, note

        reject_reason = "title_mismatch" if found_but_mismatch else "not_found"
        return None, None, reject_reason

    @staticmethod
    def _lists_an_id_of(*, api_key: str, endpoint: str, tmdb_id: int, payload: dict[str, Any], imdb_id: str | None, tvdb_id: int | None) -> bool:
        """Whether TMDB lists, for this record, the IMDb id or the TVDB id given."""
        if not (imdb_id or tvdb_id):
            return False
        listed = payload
        if endpoint == "tv":  # a show's record does not carry its other ids
            listed = IdarrRunner._tmdb_external_ids(api_key=api_key, tmdb_id=tmdb_id, asset_type=TMDB_TITLE_TYPES[endpoint])
        listed_imdb, listed_tvdb = tmdb.other_ids(listed)
        return bool((imdb_id and imdb_id == listed_imdb) or (tvdb_id and tvdb_id == listed_tvdb))

    def _load_cache_map(self, assets: list[dict[str, Any]]) -> dict[str, IdarrAssetCache]:
        keys: set[str] = set()
        for asset in assets:
            title = str(asset.get("title") or "").strip()
            asset_type = str(asset.get("type") or "").strip()
            if not title or not asset_type:
                continue
            year = asset.get("year") if isinstance(asset.get("year"), int) else None
            tmdb_id = int(asset.get("tmdb_id")) if isinstance(asset.get("tmdb_id"), int) else None
            tvdb_id = int(asset.get("tvdb_id")) if isinstance(asset.get("tvdb_id"), int) else None
            imdb_id = str(asset.get("imdb_id") or "").strip() if isinstance(asset.get("imdb_id"), str) else None
            # Match by provisional, ID-keyed, and pending:: key forms.
            keys.add(self._asset_key(asset_type=asset_type, title=title, year=year))
            keys.add(self._asset_key(asset_type=asset_type, title=title, year=year,
                                     tmdb_id=tmdb_id, tvdb_id=tvdb_id, imdb_id=imdb_id))
            keys.add(self._asset_key(asset_type="pending", title=title, year=year))
        tmdb_ids = {
            int(asset.get("tmdb_id"))
            for asset in assets
            if isinstance(asset.get("tmdb_id"), int)
        }
        tvdb_ids = {
            int(asset.get("tvdb_id"))
            for asset in assets
            if isinstance(asset.get("tvdb_id"), int)
        }
        imdb_ids = {
            str(asset.get("imdb_id") or "").strip()
            for asset in assets
            if isinstance(asset.get("imdb_id"), str) and str(asset.get("imdb_id") or "").strip()
        }

        if not keys and not tmdb_ids and not tvdb_ids and not imdb_ids:
            return {}

        conditions = []
        if keys:
            conditions.append(IdarrAssetCache.asset_key.in_(keys))
        if tmdb_ids:
            conditions.append(IdarrAssetCache.tmdb_id.in_(tmdb_ids))
        if tvdb_ids:
            conditions.append(IdarrAssetCache.tvdb_id.in_(tvdb_ids))
        if imdb_ids:
            conditions.append(IdarrAssetCache.imdb_id.in_(imdb_ids))

        if conditions:
            query = self.db.query(IdarrAssetCache).filter(or_(*conditions))
            if self._scope_token:
                query = query.filter(IdarrAssetCache.asset_key.like(f"%::scope={self._scope_token}"))
            else:
                query = query.filter(~IdarrAssetCache.asset_key.like("%::scope=%"))
            rows = query.all()
        else:
            rows = []

        by_key = {
            str(row.asset_key): row
            for row in rows
            if isinstance(row.asset_key, str) and str(row.asset_key).strip()
        }
        by_tmdb: dict[int, list[IdarrAssetCache]] = {}
        by_tvdb: dict[int, list[IdarrAssetCache]] = {}
        by_imdb: dict[str, list[IdarrAssetCache]] = {}

        for row in rows:
            if isinstance(row.tmdb_id, int):
                by_tmdb.setdefault(int(row.tmdb_id), []).append(row)
            if isinstance(row.tvdb_id, int):
                by_tvdb.setdefault(int(row.tvdb_id), []).append(row)
            if isinstance(row.imdb_id, str) and row.imdb_id.strip():
                by_imdb.setdefault(str(row.imdb_id).strip(), []).append(row)

        def _is_compatible_type(asset_type: str, row_type: str | None) -> bool:
            normalized_asset = self._normalize_asset_type(asset_type)
            normalized_row = self._normalize_asset_type(row_type)
            return bool(normalized_asset and normalized_row and normalized_asset == normalized_row)

        def _pick_cached_row(asset_type: str, candidates: list[IdarrAssetCache]) -> IdarrAssetCache | None:
            # Prefer a type-compatible row. Otherwise fall back to the first candidate only when
            # its type can't be ruled out — never a row whose *known* type differs, since
            # tmdb/tvdb/imdb ids are namespaced per media type (movie 4599 "Raising Helen" and
            # tv 4599 "Yes, Dear" are different entities). Matching across types crosses titles.
            if not candidates:
                return None
            exact = next((row for row in candidates if _is_compatible_type(asset_type, row.asset_type)), None)
            if exact is not None:
                return exact
            if self._normalize_asset_type(asset_type) is None:
                return candidates[0]  # asset's own type unknown — can't disambiguate
            return next((row for row in candidates if self._normalize_asset_type(row.asset_type) is None), None)

        def _of_another_title(asset: dict[str, Any], row: IdarrAssetCache) -> bool:
            """Whether the row goes by another TMDB id than the asset's own: a distinct title, though the two share a title and year, or a TVDB or IMDb id."""
            return isinstance(asset.get("tmdb_id"), int) and isinstance(row.tmdb_id, int) and int(asset["tmdb_id"]) != int(row.tmdb_id)

        resolved_map: dict[str, IdarrAssetCache] = {}
        for asset in assets:
            asset_type = str(asset.get("type") or "")
            asset_key = self._asset_key(
                asset_type=asset_type,
                title=str(asset.get("title") or ""),
                year=asset.get("year") if isinstance(asset.get("year"), int) else None,
            )
            if not asset_key:
                continue

            matched_row: IdarrAssetCache | None = None

            if isinstance(asset.get("tmdb_id"), int):
                matched_row = _pick_cached_row(asset_type, by_tmdb.get(int(asset["tmdb_id"]), []))

            if not matched_row and isinstance(asset.get("tvdb_id"), int):
                matched_row = _pick_cached_row(asset_type, [row for row in by_tvdb.get(int(asset["tvdb_id"]), []) if not _of_another_title(asset, row)])

            if not matched_row and isinstance(asset.get("imdb_id"), str) and str(asset.get("imdb_id") or "").strip():
                imdb_value = str(asset.get("imdb_id") or "").strip()
                matched_row = _pick_cached_row(asset_type, [row for row in by_imdb.get(imdb_value, []) if not _of_another_title(asset, row)])

            if not matched_row:
                # Fall back to exact key, then the pending:: row, so a re-scanned unmatched asset
                # keeps its cached freshness.
                key_row = by_key.get(asset_key)
                if key_row is None:
                    pending_key = self._asset_key(asset_type="pending", title=str(asset.get("title") or ""),
                                                  year=asset.get("year") if isinstance(asset.get("year"), int) else None)
                    if pending_key != asset_key:
                        key_row = by_key.get(pending_key)
                if key_row is not None and not _of_another_title(asset, key_row):
                    matched_row = key_row

            if matched_row:
                # Store under the ID-keyed form so two items with identical title/year
                # (but different TMDB IDs) each get their own slot in the map.
                id_keyed = self._asset_key(
                    asset_type=asset_type,
                    title=str(asset.get("title") or ""),
                    year=asset.get("year") if isinstance(asset.get("year"), int) else None,
                    tmdb_id=int(asset["tmdb_id"]) if isinstance(asset.get("tmdb_id"), int) else None,
                    tvdb_id=int(asset["tvdb_id"]) if isinstance(asset.get("tvdb_id"), int) else None,
                    imdb_id=str(asset.get("imdb_id") or "").strip() or None,
                )
                resolved_map[id_keyed] = matched_row

        return resolved_map

    @staticmethod
    def _search_result_rank(result: dict[str, Any] | None) -> int:
        """Return a comparable rank for a TMDB search result.

        -1 = no result; 0 = weak (low/unknown confidence or rank_fallback/year_match_only);
        1 = low; 2 = medium; 3 = high.
        """
        if result is None:
            return -1
        info = result.get("_idarr_match") or {}
        confidence = str(info.get("confidence") or "unknown").lower()
        reason = str(info.get("reason") or "").lower()
        rank = {"high": 3, "medium": 2, "low": 1, "unknown": 0}.get(confidence, 0)
        if reason in {"rank_fallback", "year_match_only"}:
            rank = min(rank, 0)
        return rank

    @staticmethod
    def _settled_without_tmdb(cache_payload: dict[str, Any]) -> bool:
        """Whether the title was last settled by hand with a TVDB or IMDb id alone."""
        history = cache_payload.get("resolution_history")
        if not cache_payload.get("resolved_manually") or not isinstance(history, list):
            return False
        settled = next((event for event in history if isinstance(event, dict) and event.get("action") == "resolve"), None)
        return settled is not None and not isinstance(settled.get("tmdb_id"), int)

    @staticmethod
    def _has_matching_id(asset: dict[str, Any]) -> bool:
        """Whether a file has an id it is matched by: a TMDB id, or the TVDB or IMDb id its title was settled with by hand."""
        if isinstance(asset.get("tmdb_id"), int):
            return True
        return bool(asset.get("_settled_without_tmdb")) and bool(asset.get("tvdb_id") or asset.get("imdb_id"))

    def _cache_row_of(self, asset: dict[str, Any], cache_map: dict[str, IdarrAssetCache], cache_key: str) -> IdarrAssetCache | None:
        """The cache row an asset goes by. With ids already known (from filename tags) it is the
        id-keyed one, so two titles of one name and year with distinct TMDB ids keep their own rows."""
        tmdb_id = int(asset["tmdb_id"]) if isinstance(asset.get("tmdb_id"), int) else None
        tvdb_id = int(asset["tvdb_id"]) if isinstance(asset.get("tvdb_id"), int) else None
        imdb_id = str(asset.get("imdb_id") or "").strip() or None
        if not (tmdb_id or tvdb_id or imdb_id):
            return cache_map.get(cache_key)
        id_key = self._asset_key(
            asset_type=str(asset.get("type") or ""),
            title=str(asset.get("title") or ""),
            year=asset.get("year") if isinstance(asset.get("year"), int) else None,
            tmdb_id=tmdb_id,
            tvdb_id=tvdb_id,
            imdb_id=imdb_id,
        )
        return cache_map.get(id_key) or cache_map.get(cache_key)

    def _enrich_assets_with_tmdb(
        self,
        assets: list[dict[str, Any]],
        tmdb_api_key: str,
        *,
        frequency_days: int,
        tvdb_frequency: int,
        recheck_limit: int | None = None,
        progress_callback: Callable[[int, int, str], None] | None = None,
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        enrichment_stats = {
            "items_considered": len(assets),
            "tmdb_assigned": 0,
            "tvdb_assigned": 0,
            "imdb_assigned": 0,
            "reclassified_tv": 0,
            "reclassified_movie": 0,
            "tmdb_search_api_calls": 0,
            "tmdb_external_id_api_calls": 0,
            "tmdb_api_calls": 0,
            "cache_prefilled": 0,
            "freshness_skipped": 0,
            "tvdb_rehydrate_calls": 0,
            "errors": 0,
            "confidence_high": 0,
            "confidence_medium": 0,
            "confidence_low": 0,
            "confidence_unknown": 0,
            "cache_checkpoint_commits": 0,
            "match_reason_counts": {},
        }
        external_ids_memo: dict[tuple[str, int], dict[str, Any]] = {}
        detail_rows: list[dict[str, Any]] = []
        cache_map = self._load_cache_map(assets)
        grouped_resolution_map: dict[str, dict[str, Any]] = {}
        grouped_season_labels_by_key: dict[str, set[str]] = {}
        grouped_subtype_labels_by_key: dict[str, set[str]] = {}
        grouped_unresolved_map: dict[str, str] = {}

        def title_key(asset: dict[str, Any]) -> str:
            """The key a title's files share: its base poster, seasons and artwork are one group."""
            return self._asset_key(
                asset_type=str(asset.get("type") or ""),
                title=str(asset.get("title") or ""),
                year=asset.get("year") if isinstance(asset.get("year"), int) else None,
            )

        used_rows: dict[int, IdarrAssetCache] = {}  # the cache rows this run's assets go by
        for asset in assets:
            grouped_cache_key = title_key(asset)
            used_row = self._cache_row_of(asset, cache_map, grouped_cache_key)
            if used_row is not None:
                used_rows[used_row.id] = used_row
            season_label = self._extract_season_label(str(asset.get("file_path") or ""))
            if season_label:
                grouped_season_labels_by_key.setdefault(grouped_cache_key, set()).add(season_label)
            _grp_subtype = str(asset.get("asset_subtype") or "").strip().lower()
            if _grp_subtype in ("logo", "background", "squareart", "card"):
                grouped_subtype_labels_by_key.setdefault(grouped_cache_key, set()).add(_grp_subtype)

        total_items = len(assets)
        progress_interval = 25
        cache_checkpoint_interval = 25 if total_items <= 500 else 100
        cache_checkpoint_assets: list[dict[str, Any]] = []
        grouped_reuse_logged_keys: set[str] = set()
        grouped_unresolved_logged_keys: set[str] = set()
        grouped_unresolved_skip_counts: dict[str, int] = {}
        grouped_unresolved_display_labels: dict[str, str] = {}
        grouped_cached_logged_keys: set[str] = set()
        verify_logged_keys: set[str] = set()
        verify_success_logged_keys: set[str] = set()
        verify_result_cache: dict[tuple, tuple] = {}
        matched_with_any_id = 0
        put_off = rechecks_put_off(used_rows.values(), frequency_days, recheck_limit)
        checked_at = {row.id: row.last_checked_at for row in used_rows.values()}  # as the run began: a save part-way does not make a title's later files recent
        if put_off:
            log_info(LogTags.IDARR, f"{len(put_off)} titles due for their {frequency_days}-day recheck wait for later runs: "
                                    f"this run rechecks the {recheck_limit} longest unchecked (Recheck Limit)")

        # Sort so base/hub posters (no season pattern) come before their season
        # sub-files within each group.  This ensures the base poster always
        # populates grouped_resolution_map first, so every season file can
        # reuse the result rather than triggering its own TMDB search.
        assets = sorted(
            assets,
            key=lambda a: (
                title_key(a),
                bool(SEASON_REGEX.search(str(a.get("file_path") or ""))),
                str(a.get("file_path") or ""),
            ),
        )

        # Titles are checked several at once. One worker holds the turn and runs the logic;
        # the others wait on TMDB, so records, counters and the database are touched by one.
        side = SideBySide()
        turns = LogTurns()
        asking: set[Any] = set()  # what a worker is asking TMDB right now
        details_at: dict[int, dict[str, Any]] = {}
        with_id = bytearray(total_items)  # by place in the list: 1 once that asset is done and has an id
        asks_at = bytearray(total_items)  # by place in the list: the searches and other-id asks that asset made
        told = {"upto": 0, "matched": 0, "asks": 0}  # what the progress lines have counted so far
        finished = 0

        def tell_progress(index: int) -> None:
            """The progress line after the asset at this place. It is worked out when it is written:
            every asset before it is done by then, so it reads as it would one at a time."""
            for place in range(told["upto"], index):
                told["matched"] += with_id[place]
                told["asks"] += asks_at[place]
            told["upto"] = index
            unmatched = index - told["matched"]
            with written_now():
                log_info(
                    LogTags.IDARR,
                    (
                        f"Processing {index}/{total_items} items... "
                        f"matched={told['matched']}, unmatched={unmatched}, "
                        f"api_calls={told['asks']}"
                    ),
                    processed=index,
                    total=total_items,
                    matched=told["matched"],
                    unmatched=unmatched,
                )

        def ask(call: Callable[..., Any], same: Any = None, /, **about: Any) -> Any:
            """One ask of TMDB, made while the other workers carry on."""
            if same is not None:
                asking.add(same)
            try:
                with side.off_turn():
                    return call(**about)
            finally:
                asking.discard(same)
                if side.on_turn:
                    side.notify()

        def settled(same: Any) -> None:
            """Wait out another worker's ask for the same answer, so it is asked once and reused."""
            while same in asking:
                side.wait()

        def check(position: int, asset: dict[str, Any]) -> None:
            nonlocal matched_with_any_id
            # Circuit breaker: bail on a sustained TMDB outage instead of timing out on every remaining asset.
            if self._tmdb_consecutive_failures >= self.TMDB_ABORT_AFTER_CONSECUTIVE_FAILURES:
                err = TmdbUnavailableError(self._tmdb_consecutive_failures, self._tmdb_last_failure_reason or "repeated TMDB failures")
                log_error(LogTags.IDARR, str(err))
                raise err
            before_tmdb = asset.get("tmdb_id")
            before_tvdb = asset.get("tvdb_id")
            before_imdb = asset.get("imdb_id")
            cache_key = title_key(asset)
            cache_row = self._cache_row_of(asset, cache_map, cache_key)
            network_lookup_performed = False

            try:
                match_confidence = "unknown"
                match_reason = "unchanged"
                match_score = 0

                grouped_resolution = grouped_resolution_map.get(cache_key)
                _asset_has_season = bool(SEASON_REGEX.search(str(asset.get("file_path") or "")))
                _group_is_confirmed_tv = grouped_resolution is not None and str(grouped_resolution.get("asset_type") or "") == "show"
                _skip_verify_due_to_group_prefill = False
                # If this asset has a different TMDB ID than the group resolved to, it's a
                # separate entity sharing a title/year — skip group prefill to avoid
                # cross-contaminating type and TVDB (e.g. movie poster alongside TV show files).
                _group_tmdb_conflicts = (
                    isinstance(asset.get("tmdb_id"), int)
                    and isinstance((grouped_resolution or {}).get("tmdb_id"), int)
                    and asset["tmdb_id"] != grouped_resolution["tmdb_id"]
                ) if grouped_resolution else False
                if grouped_resolution and (_asset_has_season or _group_is_confirmed_tv) and not _group_tmdb_conflicts:
                    grouped_prefilled = False
                    grouped_tmdb = grouped_resolution.get("tmdb_id")
                    grouped_tvdb = grouped_resolution.get("tvdb_id")
                    grouped_imdb = grouped_resolution.get("imdb_id")
                    grouped_canonical_title = str(grouped_resolution.get("canonical_title") or "").strip()
                    grouped_canonical_year = grouped_resolution.get("canonical_year") if isinstance(grouped_resolution.get("canonical_year"), int) else None

                    if not asset.get("tmdb_id") and isinstance(grouped_tmdb, int):
                        asset["tmdb_id"] = grouped_tmdb
                        grouped_prefilled = True
                    if not asset.get("tvdb_id") and isinstance(grouped_tvdb, int):
                        asset["tvdb_id"] = grouped_tvdb
                        grouped_prefilled = True
                    if not asset.get("imdb_id") and isinstance(grouped_imdb, str):
                        asset["imdb_id"] = grouped_imdb
                        grouped_prefilled = True

                    if grouped_prefilled:
                        _skip_verify_due_to_group_prefill = True
                        if isinstance(grouped_resolution.get("asset_type"), str):
                            asset["type"] = grouped_resolution["asset_type"]
                        current_title = str(asset.get("title") or "").strip()
                        if (
                            grouped_canonical_title
                            and grouped_canonical_title != current_title
                        ):
                            asset["new_title"] = grouped_canonical_title
                        if isinstance(grouped_canonical_year, int) and grouped_canonical_year != asset.get("year"):
                            asset["new_year"] = grouped_canonical_year
                        match_reason = str(grouped_resolution.get("match_reason") or "group_prefill")
                        match_confidence = str(grouped_resolution.get("match_confidence") or "high")
                        match_score = int(grouped_resolution.get("match_score") or 90)
                        if not str(asset.get("match_reason") or "").strip():
                            asset["match_reason"] = match_reason

                        if bool(app_settings.debug):
                            if cache_key not in grouped_reuse_logged_keys:
                                grouped_reuse_logged_keys.add(cache_key)
                                season_labels = grouped_season_labels_by_key.get(cache_key, set())
                                subtype_labels = grouped_subtype_labels_by_key.get(cache_key, set())
                                log_info(
                                    LogTags.IDARR,
                                    (
                                        f"↪ Reusing grouped match for “{str(asset.get('title') or '')}” ({asset.get('year')}) "
                                        f"— {self._grouped_scope_label(season_labels, subtype_labels)}"
                                    ),
                                )

                _needs_title_from_tmdb = False
                if cache_row:
                    cache_payload: dict[str, Any] = {}
                    if isinstance(cache_row.payload_json, str) and cache_row.payload_json.strip():
                        try:
                            parsed_payload = json.loads(cache_row.payload_json)
                            if isinstance(parsed_payload, dict):
                                cache_payload = parsed_payload
                        except Exception:
                            cache_payload = {}

                    cache_applied = False
                    if not asset.get("tmdb_id") and isinstance(cache_row.tmdb_id, int):
                        asset["tmdb_id"] = cache_row.tmdb_id
                        cache_applied = True
                    # Only restore tvdb_id for TV series — movies and collections never
                    # have TVDB IDs, so skip restoration to prevent stale show cache
                    # rows from contaminating movie/collection assets with a stale tvdb_id.
                    _is_show_for_prefill = str(asset.get("type") or "").strip().lower() == "show"
                    if _is_show_for_prefill and not asset.get("tvdb_id") and isinstance(cache_row.tvdb_id, int):
                        asset["tvdb_id"] = cache_row.tvdb_id
                        cache_applied = True
                    if not asset.get("imdb_id") and isinstance(cache_row.imdb_id, str):
                        asset["imdb_id"] = cache_row.imdb_id
                        cache_applied = True
                    if cache_applied:
                        enrichment_stats["cache_prefilled"] += 1
                        match_confidence = "medium"
                        match_reason = "cache_prefill"
                        match_score = 60

                    canonical_title = str(cache_payload.get("canonical_title") or "").strip()
                    canonical_year = cache_payload.get("canonical_year") if isinstance(cache_payload.get("canonical_year"), int) else None
                    current_title = str(asset.get("title") or "").strip()
                    if (
                        canonical_title
                        and canonical_title != current_title
                        and not str(asset.get("new_title") or "").strip()
                    ):
                        asset["new_title"] = canonical_title
                    if isinstance(canonical_year, int) and canonical_year != asset.get("year") and not isinstance(asset.get("new_year"), int):
                        asset["new_year"] = canonical_year

                    # Manual resolves surface a picker on conflict instead of replacing by mtime.
                    if bool(cache_payload.get("resolved_manually")):
                        asset["_resolved_manually"] = True
                    if self._settled_without_tmdb(cache_payload):
                        asset["_settled_without_tmdb"] = True

                    # If the item was manually resolved but the canonical title was never
                    # stored (e.g. resolved before the canonical_title fix was added),
                    # mark it for a forced TMDB verify on this run.
                    # NOTE: Check cache_payload["canonical_title"] not asset["new_title"].
                    # new_title is only set when the canonical title differs from the current
                    # title, so checking it causes an infinite verify loop when they match.
                    if (
                        isinstance(asset.get("tmdb_id"), int)
                        and bool(cache_payload.get("resolved_manually"))
                        and not str(cache_payload.get("canonical_title") or "").strip()
                        and bool(tmdb_api_key)
                    ):
                        _needs_title_from_tmdb = True

                waits = cache_row is not None and cache_row.id in put_off  # its recheck is another run's: as good as recent in this one
                last_checked = checked_at.get(cache_row.id, cache_row.last_checked_at) if cache_row else None
                general_recent = waits or is_recent(last_checked, frequency_days)
                tvdb_recent = waits or is_recent(last_checked, tvdb_frequency)

                unresolved_reason = grouped_unresolved_map.get(cache_key)
                skip_grouped_unresolved_search = False
                if (
                    unresolved_reason
                    and not asset.get("tmdb_id")
                ):
                    skip_grouped_unresolved_search = True
                    grouped_unresolved_skip_counts[cache_key] = int(grouped_unresolved_skip_counts.get(cache_key, 0)) + 1
                    if cache_key not in grouped_unresolved_display_labels:
                        grouped_unresolved_display_labels[cache_key] = (
                            f"“{str(asset.get('title') or '')}” ({asset.get('year')})"
                        )
                    match_reason = unresolved_reason
                    if not str(asset.get("match_reason") or "").strip():
                        asset["match_reason"] = unresolved_reason
                    if bool(app_settings.debug):
                        if cache_key not in grouped_unresolved_logged_keys:
                            grouped_unresolved_logged_keys.add(cache_key)
                            season_labels = grouped_season_labels_by_key.get(cache_key, set())
                            subtype_labels = grouped_subtype_labels_by_key.get(cache_key, set())
                            log_info(
                                LogTags.IDARR,
                                (
                                    f"↪ Grouped unresolved for “{str(asset.get('title') or '')}” ({asset.get('year')}) "
                                    f"— {self._grouped_scope_label(season_labels, subtype_labels)} [{unresolved_reason}] "
                                    f"(still unmatched; skipping repeated TMDB searches for grouped duplicates)"
                                ),
                            )

                if isinstance(asset.get("tmdb_id"), int) and not _skip_verify_due_to_group_prefill and (not general_recent or _needs_title_from_tmdb):
                    if bool(app_settings.debug):
                        _verify_log_key = f"{cache_key}::tmdb={int(asset['tmdb_id'])}"
                        if _verify_log_key not in verify_logged_keys:
                            verify_logged_keys.add(_verify_log_key)
                            reason_label = "title missing after resolve" if _needs_title_from_tmdb and general_recent else "stale cache"
                            log_info(
                                LogTags.IDARR,
                                (
                                    f"🔎 Verifying existing TMDB ID {int(asset['tmdb_id'])} for "
                                    f"“{str(asset.get('title') or '')}” ({asset.get('year')}) "
                                    f"[{str(asset.get('type') or 'movie')}] ({reason_label})"
                                ),
                            )
                    _verify_tmdb_id = int(asset["tmdb_id"])
                    _verify_asset_type = str(asset.get("type") or "movie")
                    _verify_cache_key = (_verify_tmdb_id, _verify_asset_type)
                    settled(("verify", _verify_cache_key))
                    if _verify_cache_key in verify_result_cache:
                        verified_payload, verified_type, verify_note = verify_result_cache[_verify_cache_key]
                    else:
                        verified_payload, verified_type, verify_note = ask(
                            self._tmdb_verify_id, ("verify", _verify_cache_key),
                            api_key=tmdb_api_key,
                            tmdb_id=_verify_tmdb_id,
                            asset_type=_verify_asset_type,
                            title=str(asset.get("title") or ""),
                            year=asset.get("year") if isinstance(asset.get("year"), int) else None,
                            imdb_id=asset.get("imdb_id") if isinstance(asset.get("imdb_id"), str) else None,
                            tvdb_id=asset.get("tvdb_id") if isinstance(asset.get("tvdb_id"), int) else None,
                        )
                        verify_result_cache[_verify_cache_key] = (verified_payload, verified_type, verify_note)
                        network_lookup_performed = True

                    if verified_payload:
                        _verified_title = str(verified_payload.get("title") or verified_payload.get("name") or "").strip()
                        _verified_year = IdarrRunner._candidate_year(verified_payload)
                        if bool(app_settings.debug):
                            _verify_success_log_key = f"{cache_key}::tmdb={int(asset['tmdb_id'])}"
                            if _verify_success_log_key not in verify_success_logged_keys:
                                verify_success_logged_keys.add(_verify_success_log_key)
                                _verified_by = " by its IMDb/TVDB ids (TMDB changed its title or year)" if verify_note == "other_ids" else ""
                                log_info(
                                    LogTags.IDARR,
                                    (
                                        f"✓ Verified existing TMDB ID {int(asset['tmdb_id'])}{_verified_by}: "
                                        f"{_verified_title} ({_verified_year or asset.get('year')})"
                                    ),
                                )
                        if verified_type in TITLE_TYPES and verified_type != str(asset.get("type") or ""):
                            asset["type"] = verified_type
                            enrichment_stats["reclassified_tv"] += 1 if verified_type == "show" else 0

                        # Propagate verified TMDB title/year — TMDB is canonical, always wins
                        _current_title = str(asset.get("title") or "").strip()
                        if _verified_title and _verified_title != _current_title:
                            asset["new_title"] = _verified_title
                        if isinstance(_verified_year, int) and _verified_year != asset.get("year"):
                            asset["new_year"] = _verified_year

                        # TMDB verification is authoritative — always apply its imdb_id.
                        # This also corrects an imdb_id that was incorrectly inherited from
                        # a different movie sharing the same title/year in the cache.
                        if isinstance(verified_payload.get("imdb_id"), str):
                            asset["imdb_id"] = str(verified_payload.get("imdb_id"))
                    else:
                        removed_tmdb = asset.get("tmdb_id")
                        asset["tmdb_id"] = None
                        asset["match_reason"] = "tmdb_removed"
                        match_reason = "tmdb_removed"
                        if bool(app_settings.debug):
                            _asset_title = str(asset.get("title") or "")
                            if verify_note == "title_mismatch":
                                log_warning(
                                    LogTags.IDARR,
                                    f"❌ TMDB title mismatch for \"{_asset_title}\": ID {removed_tmdb} exists but title similarity too low — clearing for re-search",
                                )
                            else:
                                log_warning(
                                    LogTags.IDARR,
                                    f"❌ TMDB ID {removed_tmdb} no longer exists for \"{_asset_title}\" — clearing for re-search",
                                )

                if not asset.get("tmdb_id") and not general_recent and not skip_grouped_unresolved_search:
                    if bool(app_settings.debug):
                        media_label = "show" if str(asset.get("type") or "") == "show" else "movie"
                        log_info(
                            LogTags.IDARR,
                            f"🔍 Searching TMDB for “{str(asset.get('title') or '')}” ({asset.get('year')}) [{media_label}]...",
                        )

                    enrichment_stats["tmdb_search_api_calls"] += 1
                    asks_at[position] += 1
                    search_result, search_reason = ask(
                        self._tmdb_search,
                        api_key=tmdb_api_key,
                        title=str(asset.get("title") or ""),
                        asset_type=str(asset.get("type") or "movie"),
                        year=asset.get("year") if isinstance(asset.get("year"), int) else None,
                        tmdb_id=asset.get("tmdb_id") if isinstance(asset.get("tmdb_id"), int) else None,
                        tvdb_id=asset.get("tvdb_id") if isinstance(asset.get("tvdb_id"), int) else None,
                        imdb_id=str(asset.get("imdb_id")) if isinstance(asset.get("imdb_id"), str) else None,
                    )
                    if search_reason == "ambiguous":
                        log_warning(
                            LogTags.IDARR,
                            (
                                f"🤷 Ambiguous result for “{str(asset.get('title') or '')}” "
                                f"({asset.get('year')}) [{str(asset.get('type') or 'movie')}] — Multiple possible matches found."
                            ),
                        )
                        asset["match_reason"] = "ambiguous"
                        grouped_unresolved_map.setdefault(cache_key, "ambiguous")
                        return

                    _exact_reasons = {"exact", "original_title", "exact_transform", "original_transform", "id", "id_transform", "alternate_title", "alternate_transform"}
                    if (
                        search_result
                        and str(asset.get("type")) == "collection"
                        and not isinstance(asset.get("year"), int)
                        and search_reason not in _exact_reasons
                    ):
                        if bool(app_settings.debug):
                            _rejected_title = str(search_result.get("title") or search_result.get("name") or "")
                            log_debug(
                                LogTags.IDARR,
                                f"⊘ Rejected '{search_reason}' match for yearless collection \"{str(asset.get('title') or '')}\": {_rejected_title}",
                            )
                        search_result = None
                        search_reason = None

                    # When type was inferred (no TVDB tag / season suffix), search the
                    # alternate endpoint too and keep whichever result is more confident.
                    # This avoids committing to “movie” just because no season hint exists.
                    if bool(asset.get("type_is_inferred")) and str(asset.get("type") or "") in LIBRARY_TYPES:
                        _primary_rank = self._search_result_rank(search_result)
                        _current_type = str(asset.get("type") or "")
                        _alt_type = "show" if _current_type == "movie" else "movie"
                        if bool(app_settings.debug):
                            _title_val = str(asset.get("title") or "")
                            log_info(LogTags.IDARR, f"Type inferred - also searching {_alt_type}: {_title_val!r}")
                        enrichment_stats["tmdb_search_api_calls"] += 1
                        asks_at[position] += 1
                        alt_result, alt_reason = ask(
                            self._tmdb_search,
                            api_key=tmdb_api_key,
                            title=str(asset.get("title") or ""),
                            asset_type=_alt_type,
                            year=asset.get("year") if isinstance(asset.get("year"), int) else None,
                            tmdb_id=asset.get("tmdb_id") if isinstance(asset.get("tmdb_id"), int) else None,
                            tvdb_id=asset.get("tvdb_id") if isinstance(asset.get("tvdb_id"), int) else None,
                            imdb_id=str(asset.get("imdb_id")) if isinstance(asset.get("imdb_id"), str) else None,
                        )
                        if alt_reason == "ambiguous":
                            asset["match_reason"] = "ambiguous"
                            grouped_unresolved_map.setdefault(cache_key, "ambiguous")
                            return
                        _alt_rank = self._search_result_rank(alt_result)
                        _both_confident_and_close = (
                            alt_result is not None
                            and _alt_rank >= 1 and _primary_rank >= 1
                            and (
                                _alt_rank == _primary_rank
                                or (_alt_rank >= 2 and _primary_rank >= 2 and abs(_alt_rank - _primary_rank) <= 1)
                            )
                        )
                        if _both_confident_and_close:
                            asset["match_reason"] = "ambiguous"
                            grouped_unresolved_map.setdefault(cache_key, "ambiguous")
                            return
                        if alt_result and _alt_rank > _primary_rank:
                            search_result = alt_result
                            asset['type'] = _alt_type
                            if _alt_type == "show":
                                enrichment_stats["reclassified_tv"] += 1
                            else:
                                enrichment_stats["reclassified_movie"] += 1
                        if bool(app_settings.debug) and not search_result:
                            _title_warn = str(asset.get("title") or "")
                            _year_warn = asset.get("year")
                            log_warning(
                                LogTags.IDARR,
                                f"No confident match found for {_title_warn!r} ({_year_warn})",
                            )
                    if (
                        not search_result
                        and not asset.get("tmdb_id")
                    ):
                        grouped_unresolved_map.setdefault(cache_key, str(asset.get("match_reason") or "no_match"))

                    network_lookup_performed = True
                    if search_result and isinstance(search_result.get("id"), int):
                        asset["tmdb_id"] = int(search_result["id"])

                        # Check if this TMDB ID is already resolved in the cache
                        # (e.g. the same title was previously resolved with a TMDB tag).
                        # If so, pull the data from that row and skip re-enrichment.
                        _post_search_id_key = self._asset_key(
                            asset_type=str(asset.get("type") or ""),
                            title=str(asset.get("title") or ""),
                            year=asset.get("year") if isinstance(asset.get("year"), int) else None,
                            tmdb_id=int(search_result["id"]),
                        )
                        _post_search_cache_row = cache_map.get(_post_search_id_key)
                        if _post_search_cache_row is not None and isinstance(_post_search_cache_row.payload_json, str):
                            try:
                                _cached_payload = json.loads(_post_search_cache_row.payload_json)
                            except Exception:
                                _cached_payload = {}
                            if _cached_payload:
                                for _f in ("new_title", "new_year", "tvdb_id", "imdb_id"):
                                    _src_key = {"new_title": "canonical_title", "new_year": "canonical_year"}.get(_f, _f)
                                    _val = _cached_payload.get(_src_key)
                                    if _val is not None and not asset.get(_f):
                                        asset[_f] = _val
                                if isinstance(_post_search_cache_row.tvdb_id, int) and not asset.get("tvdb_id"):
                                    asset["tvdb_id"] = int(_post_search_cache_row.tvdb_id)
                                if isinstance(_post_search_cache_row.imdb_id, str) and not asset.get("imdb_id"):
                                    asset["imdb_id"] = str(_post_search_cache_row.imdb_id)
                                asset["match_reason"] = "cache_hit_post_search"
                                cache_row = _post_search_cache_row

                        # Propagate TMDB canonical title/year to asset for filename generation
                        _tmdb_title = str(search_result.get("title") or search_result.get("name") or "").strip()
                        _tmdb_year = IdarrRunner._candidate_year(search_result)
                        current_title = str(asset.get("title") or "").strip()
                        if (
                            _tmdb_title
                            and _tmdb_title != current_title
                        ):
                            asset["new_title"] = _tmdb_title
                        if isinstance(_tmdb_year, int) and _tmdb_year != asset.get("year"):
                            asset["new_year"] = _tmdb_year
                        classification = self._classify_search_match(
                            candidate=search_result,
                            title=str(asset.get("title") or ""),
                            year=asset.get("year") if isinstance(asset.get("year"), int) else None,
                        )
                        match_confidence = str(classification.get("confidence") or "unknown")
                        match_reason = str(classification.get("reason") or "rank_fallback")
                        match_score = int(classification.get("score") or 0)
                        asset["match_reason"] = match_reason

                        had_existing_ids = bool(before_tmdb or before_tvdb or before_imdb)
                        if self._is_low_confidence_alternate_match(
                            match_reason=match_reason,
                            match_confidence=match_confidence,
                            match_score=match_score,
                        ) and not had_existing_ids:
                            asset["review_required"] = True
                            asset["pending_reason"] = "low_confidence_alternate"
                            asset["match_reason"] = "low_confidence_alternate"
                            match_reason = "low_confidence_alternate"
                            match_confidence = "low"
                            if match_score > 55:
                                match_score = 55
                            grouped_unresolved_map.setdefault(cache_key, "low_confidence_alternate")

                            if bool(app_settings.debug):
                                log_warning(
                                    LogTags.IDARR,
                                    (
                                        f"↺ Review required for alternate-title match: "
                                        f"\"{str(asset.get('title') or '')}\" ({asset.get('year')})"
                                    ),
                                )
                        elif self._is_low_confidence_alternate_match(
                            match_reason=match_reason,
                            match_confidence=match_confidence,
                            match_score=match_score,
                        ) and bool(app_settings.debug):
                            log_info(
                                LogTags.IDARR,
                                (
                                    f"Retaining existing IDs for \"{str(asset.get('title') or '')}\" "
                                    f"({asset.get('year')}); skipping low-confidence pending escalation"
                                ),
                            )

                        if bool(app_settings.debug):
                            matched_title = str(search_result.get("title") or search_result.get("name") or str(asset.get("title") or "")).strip()
                            matched_year = IdarrRunner._candidate_year(search_result) or asset.get("year")
                            media_label = "show" if str(asset.get("type") or "") == "show" else "movie"
                            log_info(
                                LogTags.IDARR,
                                (
                                    f"🎯 {match_reason} match: "
                                    f"→ {matched_title} ({matched_year}) [{asset.get('tmdb_id')}] [{media_label}]"
                                ),
                            )

                # An id tag on disk that disagrees with the authoritative cache row (e.g. an artwork
                # filename imported with the wrong {imdb-...}) — re-fetch from TMDB and overwrite it.
                _cache_imdb = str(getattr(cache_row, "imdb_id", "") or "").strip() if cache_row is not None else ""
                _asset_imdb = str(asset.get("imdb_id") or "").strip()
                _imdb_tag_conflicts = bool(_cache_imdb and _asset_imdb and _asset_imdb.lower() != _cache_imdb.lower())
                _cache_tvdb = getattr(cache_row, "tvdb_id", None) if cache_row is not None else None
                _tvdb_tag_conflicts = bool(isinstance(_cache_tvdb, int) and isinstance(asset.get("tvdb_id"), int) and asset["tvdb_id"] != _cache_tvdb)

                should_fetch_external_ids = False
                _stale_reverify = False
                if isinstance(asset.get("tmdb_id"), int):
                    _asset_type = str(asset.get("type") or "").strip().lower()
                    _is_movie = _asset_type == "movie"
                    _is_show = _asset_type == "show"
                    missing_imdb = not bool(asset.get("imdb_id"))
                    missing_tvdb = not bool(asset.get("tvdb_id"))
                    if _is_movie and missing_imdb and not general_recent:
                        should_fetch_external_ids = True
                    if _is_show and missing_imdb and not general_recent:
                        should_fetch_external_ids = True
                    if _is_show and missing_tvdb and not tvdb_recent:
                        should_fetch_external_ids = True
                    # A present-but-wrong tag beats freshness — re-derive it authoritatively.
                    if (_is_movie or _is_show) and (_imdb_tag_conflicts or _tvdb_tag_conflicts):
                        should_fetch_external_ids = True
                    # Present-and-consistent ids still go stale when TMDB relinks a title
                    # upstream; once the freshness window lapses, re-verify them.
                    # TV only — movie details already carry imdb_id, applied by the stale
                    # verify pass above; /tv details do not, so TV needs external_ids here.
                    if _is_show and not should_fetch_external_ids and not general_recent:
                        should_fetch_external_ids = True
                        _stale_reverify = True

                if should_fetch_external_ids and isinstance(asset.get("tmdb_id"), int):
                    is_show_asset = str(asset.get("type") or "").strip().lower() == "show"
                    _memo_key = (str(asset.get("type") or "movie"), int(asset["tmdb_id"]))
                    settled(("other ids", _memo_key))
                    _memo_hit = _memo_key in external_ids_memo
                    if bool(app_settings.debug):
                        _rehydrate_title = str(asset.get("title") or "unknown")
                        _rehydrate_tmdb_id = str(asset.get("tmdb_id") or "?")
                        _rehydrate_type = str(asset.get("type") or "movie")
                        _need = []
                        if not bool(asset.get("imdb_id")):
                            _need.append("imdb_id missing")
                        elif _imdb_tag_conflicts:
                            _need.append(f"imdb_id conflict (file {_asset_imdb} ≠ cache {_cache_imdb})")
                        if is_show_asset and not bool(asset.get("tvdb_id")):
                            _need.append("tvdb_id missing")
                        elif is_show_asset and _tvdb_tag_conflicts:
                            _need.append("tvdb_id conflict")
                        if _stale_reverify:
                            _need.append(f"periodic re-verify (unchecked in {frequency_days}d)")
                        _fetch_verb = "Reusing this run's external IDs" if _memo_hit else "Fetching external IDs"
                        log_debug(
                            LogTags.IDARR,
                            f"\U0001f504 {_fetch_verb} for {_rehydrate_title} [{_rehydrate_tmdb_id}] ({_rehydrate_type}) — {', '.join(_need)}",
                        )
                    external_ids = external_ids_memo.get(_memo_key)
                    if external_ids is None:
                        enrichment_stats["tmdb_external_id_api_calls"] += 1
                        asks_at[position] += 1
                        external_ids = ask(
                            self._tmdb_external_ids, ("other ids", _memo_key),
                            api_key=tmdb_api_key,
                            tmdb_id=int(asset["tmdb_id"]),
                            asset_type=str(asset.get("type") or "movie"),
                        )
                        if any(tmdb.other_ids(external_ids)):
                            external_ids_memo[_memo_key] = external_ids
                    network_lookup_performed = True
                    tmdb_imdb_id, tmdb_tvdb_id = tmdb.other_ids(external_ids)
                    if tmdb_imdb_id and (not asset.get("imdb_id") or _imdb_tag_conflicts or _stale_reverify):
                        asset["imdb_id"] = tmdb_imdb_id
                    if is_show_asset and tmdb_tvdb_id and (not asset.get("tvdb_id") or _tvdb_tag_conflicts or _stale_reverify):
                        asset["tvdb_id"] = tmdb_tvdb_id
                    if is_show_asset and not before_tvdb and isinstance(asset.get("tvdb_id"), int):
                        enrichment_stats["tvdb_rehydrate_calls"] += 1
                    if bool(app_settings.debug):
                        _resolved = []
                        if isinstance(asset.get("imdb_id"), str) and asset.get("imdb_id") != before_imdb:
                            _resolved.append(f"imdb_id={asset['imdb_id']}" + (f" (corrected from {before_imdb})" if before_imdb else ""))
                        if isinstance(asset.get("tvdb_id"), int) and asset.get("tvdb_id") != before_tvdb:
                            _resolved.append(f"tvdb_id={asset['tvdb_id']}" + (f" (corrected from {before_tvdb})" if before_tvdb else ""))
                        if _resolved:
                            log_debug(
                                LogTags.IDARR,
                                f"✓ Rehydrated external IDs for {str(asset.get('title') or 'unknown')} [{asset.get('tmdb_id')}]: {', '.join(_resolved)}",
                            )
                        elif _imdb_tag_conflicts or _tvdb_tag_conflicts:
                            log_debug(
                                LogTags.IDARR,
                                f"✓ TMDB confirmed this file's tags for {str(asset.get('title') or 'unknown')} [{asset.get('tmdb_id')}]; cache row corrected to match",
                            )
                        else:
                            log_debug(
                                LogTags.IDARR,
                                f"○ Rehydrate returned nothing new for {str(asset.get('title') or 'unknown')} [{asset.get('tmdb_id')}]",
                            )
                    if match_reason == "unchanged":
                        match_reason = "external_ids_rehydrate"
                        if match_confidence == "unknown":
                            match_confidence = "medium"
                        if match_score == 0:
                            match_score = 55

                if not network_lookup_performed and (general_recent or tvdb_recent):
                    enrichment_stats["freshness_skipped"] += 1
                    if bool(app_settings.debug):
                        _cached_tmdb_id = asset.get("tmdb_id") if isinstance(asset.get("tmdb_id"), int) else None
                        _cached_tvdb_id = asset.get("tvdb_id") if isinstance(asset.get("tvdb_id"), int) else None
                        _cached_imdb_id = str(asset.get("imdb_id") or "").strip() or None
                        _cached_log_key = (
                            f"{cache_key}::tmdb={_cached_tmdb_id}" if _cached_tmdb_id
                            else f"{cache_key}::tvdb={_cached_tvdb_id}" if _cached_tvdb_id
                            else f"{cache_key}::imdb={_cached_imdb_id}" if _cached_imdb_id
                            else cache_key
                        )
                        if _cached_log_key not in grouped_cached_logged_keys:
                            grouped_cached_logged_keys.add(_cached_log_key)
                            display_title = str(asset.get("title") or "unknown").strip() or "unknown"
                            display_year = asset.get("year") if isinstance(asset.get("year"), int) else None
                            year_label = str(display_year) if isinstance(display_year, int) else "None"
                            season_labels = grouped_season_labels_by_key.get(cache_key, set())
                            subtype_labels = grouped_subtype_labels_by_key.get(cache_key, set())
                            grouped_suffix = ""
                            if subtype_labels or season_labels:
                                grouped_suffix = f" — {self._grouped_scope_label(season_labels, subtype_labels)}"

                            has_tmdb_id = isinstance(_cached_tmdb_id, int)
                            has_tvdb_id = isinstance(_cached_tvdb_id, int)
                            has_imdb_id = bool(_cached_imdb_id)
                            has_any_id = bool(has_tmdb_id or has_tvdb_id or has_imdb_id)

                            cache_state_label = "cached and unchanged"
                            if not has_any_id:
                                cache_state_label = "cached unresolved (no IDs, still unmatched)"
                            elif not has_tmdb_id:
                                cache_state_label = "cached unchanged (no TMDB ID; using TVDB/IMDB only)" if self._has_matching_id(asset) else "cached, still pending (no TMDB ID)"

                            id_suffix = ""
                            if has_tmdb_id:
                                id_suffix = f" {{tmdb-{_cached_tmdb_id}}}"
                            elif has_tvdb_id:
                                id_suffix = f" {{tvdb-{_cached_tvdb_id}}}"
                            elif has_imdb_id:
                                id_suffix = f" {{imdb-{_cached_imdb_id}}}"

                            log_debug(
                                LogTags.IDARR,
                                f"📦 Cached metadata reused, no upsert needed: {display_title} ({year_label}){id_suffix}{grouped_suffix} [{cache_state_label}]",
                            )

                after_tmdb = asset.get("tmdb_id")
                after_tvdb = asset.get("tvdb_id")
                after_imdb = asset.get("imdb_id")

                if not before_tmdb and after_tmdb:
                    enrichment_stats["tmdb_assigned"] += 1
                if not before_tvdb and after_tvdb:
                    enrichment_stats["tvdb_assigned"] += 1
                if not before_imdb and after_imdb:
                    enrichment_stats["imdb_assigned"] += 1

                review_required = bool(asset.get("review_required", False))
                has_any_id = bool(after_tmdb or after_tvdb or after_imdb) and not review_required
                # From here has_id says matched: a file with only a TVDB or IMDb id waits in Pending.
                asset["has_id"] = has_any_id and self._has_matching_id(asset)
                if not asset["has_id"] and not str(asset.get("match_reason") or "").strip():
                    asset["match_reason"] = "no_match"

                if (before_tmdb, before_tvdb, before_imdb) != (after_tmdb, after_tvdb, after_imdb):
                    if match_confidence == "high":
                        enrichment_stats["confidence_high"] += 1
                    elif match_confidence == "medium":
                        enrichment_stats["confidence_medium"] += 1
                    elif match_confidence == "low":
                        enrichment_stats["confidence_low"] += 1
                    else:
                        enrichment_stats["confidence_unknown"] += 1

                    reason_counts = enrichment_stats.get("match_reason_counts")
                    if isinstance(reason_counts, dict):
                        reason_counts[match_reason] = int(reason_counts.get(match_reason, 0)) + 1

                    details_at[position] = (
                        {
                            "title": asset.get("title"),
                            "type": asset.get("type"),
                            "year": asset.get("year"),
                            "before": {"tmdb": before_tmdb, "tvdb": before_tvdb, "imdb": before_imdb},
                            "after": {"tmdb": after_tmdb, "tvdb": after_tvdb, "imdb": after_imdb},
                            "match_confidence": match_confidence,
                            "match_reason": match_reason,
                            "match_score": match_score,
                        }
                    )

                if has_any_id:
                    canonical_title = str(asset.get("new_title") or asset.get("title") or "").strip()
                    canonical_year = asset.get("new_year") if isinstance(asset.get("new_year"), int) else (asset.get("year") if isinstance(asset.get("year"), int) else None)
                    grouped_resolution_map[cache_key] = {
                        "tmdb_id": asset.get("tmdb_id") if isinstance(asset.get("tmdb_id"), int) else None,
                        "tvdb_id": asset.get("tvdb_id") if isinstance(asset.get("tvdb_id"), int) else None,
                        "imdb_id": asset.get("imdb_id") if isinstance(asset.get("imdb_id"), str) else None,
                        "asset_type": str(asset.get("type") or ""),
                        "canonical_title": canonical_title,
                        "canonical_year": canonical_year,
                        "match_reason": str(asset.get("match_reason") or match_reason),
                        "match_confidence": match_confidence,
                        "match_score": match_score,
                    }
            except Exception as exc:
                enrichment_stats["errors"] += 1
                asset["has_id"] = bool(asset.get("has_id")) and self._has_matching_id(asset)
                log_warning(LogTags.IDARR, f"TMDB enrichment failed for '{asset.get('title', 'unknown')}': {exc}")

            asset["_cache_touch"] = network_lookup_performed
            if bool(asset.get("has_id")):
                matched_with_any_id += 1
                with_id[position] = 1

            cache_checkpoint_assets.append(asset)
            if cache_checkpoint_interval > 0 and len(cache_checkpoint_assets) >= cache_checkpoint_interval:
                try:
                    self._store_asset_cache_rows(cache_checkpoint_assets)
                    self.db.commit()
                    enrichment_stats["cache_checkpoint_commits"] = int(enrichment_stats.get("cache_checkpoint_commits", 0)) + 1
                    if bool(app_settings.debug):
                        log_debug(
                            LogTags.IDARR,
                            f"Checkpoint cache commit complete: rows={len(cache_checkpoint_assets)}",
                        )
                except Exception as exc:
                    self.db.rollback()
                    log_warning(LogTags.IDARR, f"Incremental cache checkpoint commit failed: {exc}")
                finally:
                    cache_checkpoint_assets.clear()

            index = position + 1
            if total_items > 0 and (index == 1 or index % progress_interval == 0 or index == total_items):
                turns.write(position, lambda: tell_progress(index))  # in its place in the list, after this asset's own lines
            # The job's own progress follows the assets done so far, in whatever order they finish
            done = finished + 1
            if progress_callback and total_items > 0 and (done == 1 or done % progress_interval == 0 or done == total_items):
                try:
                    progress_callback(
                        done,
                        total_items,
                        (
                            f"Checking {done}/{total_items} assets "
                            f"(matched={matched_with_any_id}, unmatched={max(0, done - matched_with_any_id)})"
                        ),
                    )
                except Exception:  # nosec B110
                    pass

        def handle(item: tuple[int, dict[str, Any]]) -> None:
            """One asset of the run. Side by side its log lines wait for their place, so the log reads in title order."""
            nonlocal finished
            position, asset = item
            held = side.on_turn
            if held:
                hold_lines(lambda line: turns.write(position, line))
            try:
                check(position, asset)
            finally:
                finished += 1
                if held:
                    hold_lines(None)
                turns.done(position)

        try:
            side.each(list(enumerate(assets)), handle, workers=self.LOOKUP_WORKERS, together=lambda item: title_key(item[1]), name="idarr-lookup",
                      around=tmdb.kept_connection)  # a worker keeps one connection to TMDB open for all its lookups
        finally:
            turns.flush()
        detail_rows.extend(details_at[position] for position in sorted(details_at))

        if cache_checkpoint_assets:
            try:
                self._store_asset_cache_rows(cache_checkpoint_assets)
                self.db.commit()
                enrichment_stats["cache_checkpoint_commits"] = int(enrichment_stats.get("cache_checkpoint_commits", 0)) + 1
                if bool(app_settings.debug):
                    log_debug(
                        LogTags.IDARR,
                        f"Final checkpoint cache commit complete: rows={len(cache_checkpoint_assets)}",
                    )
            except Exception as exc:
                self.db.rollback()
                log_warning(LogTags.IDARR, f"Final incremental cache checkpoint commit failed: {exc}")

        if grouped_unresolved_skip_counts:
            skipped_total = sum(int(value or 0) for value in grouped_unresolved_skip_counts.values())
            unresolved_titles = len(grouped_unresolved_skip_counts)
            log_info(
                LogTags.IDARR,
                (
                    f"Grouped unresolved dedupe summary: skipped {skipped_total} repeated TMDB search(es) "
                    f"across {unresolved_titles} title(s). Assets remain unmatched until resolved."
                ),
            )
            if bool(app_settings.debug):
                for unresolved_key, skipped_count in sorted(
                    grouped_unresolved_skip_counts.items(),
                    key=lambda item: int(item[1]),
                    reverse=True,
                ):
                    display_label = grouped_unresolved_display_labels.get(unresolved_key, unresolved_key)
                    unresolved_reason = grouped_unresolved_map.get(unresolved_key, "no_match")
                    log_debug(
                        LogTags.IDARR,
                        (
                            f"Grouped unresolved detail: {display_label} "
                            f"— skipped_repeated_searches={int(skipped_count)} reason={unresolved_reason}"
                        ),
                    )

        enrichment_stats["tmdb_api_calls"] = int(enrichment_stats.get("tmdb_search_api_calls", 0)) + int(
            enrichment_stats.get("tmdb_external_id_api_calls", 0)
        )

        return enrichment_stats, detail_rows

    def handle_data(
        self,
        assets: list[dict[str, Any]],
        tmdb_api_key: str,
        *,
        frequency_days: int,
        tvdb_frequency: int,
        recheck_limit: int | None = None,
        progress_callback: Callable[[int, int, str], None] | None = None,
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        return self._enrich_assets_with_tmdb(
            assets,
            tmdb_api_key,
            frequency_days=frequency_days,
            tvdb_frequency=tvdb_frequency,
            recheck_limit=recheck_limit,
            progress_callback=progress_callback,
        )

    def _find_unsupported_image_files(self, source_dir: Path, *, is_asset_drive: bool = False) -> list[Path]:
        """Return files with recognised-but-unsupported image extensions (e.g. .svg, .gif)."""
        result: list[Path] = []
        dirs_to_scan: list[Path]
        if is_asset_drive:
            dirs_to_scan = [
                source_dir / subtype
                for subtype in ("logos", "backgrounds", "squareart", "cards")
                if (source_dir / subtype).is_dir()
            ]
        else:
            dirs_to_scan = [source_dir]
        for scan_dir in dirs_to_scan:
            result.extend(
                Path(entry.path)
                for entry in iter_file_entries(scan_dir, UNSUPPORTED_IMAGE_EXTENSIONS, recursive=False)
                if not entry.name.startswith(".")
            )
        return result

    def _remove_non_images(self, source_dir: Path, dry_run: bool) -> tuple[int, int]:
        removed_count = 0
        skipped_count = 0

        for entry in iter_file_entries(source_dir, recursive=False, strict=True):
            if Path(entry.name).suffix.lower() in IMAGE_EXTENSIONS:
                continue

            if dry_run:
                skipped_count += 1
                continue

            Path(entry.path).unlink(missing_ok=True)
            removed_count += 1

        return removed_count, skipped_count

    def _asset_key(self, *, asset_type: str, title: str, year: int | None,
                   tmdb_id: int | None = None, tvdb_id: int | None = None,
                   imdb_id: str | None = None) -> str:
        """Delegate to the canonical model-level key builder, injecting the current scope token.

        Pass tmdb_id/tvdb_id/imdb_id to produce a resolved (ID-keyed) form.
        Omit all ID args to produce the provisional title/year-only form used for
        grouping and pending/ignore lookups.
        """
        return build_idarr_asset_key(asset_type, title, year, self._scope_token,
                                     tmdb_id=tmdb_id, tvdb_id=tvdb_id, imdb_id=imdb_id)

    @staticmethod
    def _pending_conflict_token(source_path: str | None) -> str | None:
        raw_source_path = str(source_path or "").strip()
        if not raw_source_path:
            return None

        normalized = raw_source_path
        try:
            normalized = str(Path(raw_source_path).resolve())
        except Exception:
            normalized = raw_source_path

        return hashlib.sha1(normalized.encode("utf-8"), usedforsecurity=False).hexdigest()[:12]

    def _pending_asset_key(
        self,
        *,
        asset_type: str,
        title: str,
        year: int | None,
        pending_reason: str | None = None,
        source_path: str | None = None,
    ) -> str:
        base_key = self._asset_key(asset_type=asset_type, title=title, year=year)
        reason = str(pending_reason or "").strip().lower()
        if reason != "rename_conflict":
            return base_key

        conflict_token = self._pending_conflict_token(source_path)
        if not conflict_token:
            return base_key

        if self._scope_token:
            scope_suffix = f"::scope={self._scope_token}"
            if base_key.endswith(scope_suffix):
                key_without_scope = base_key[: -len(scope_suffix)]
                return f"{key_without_scope}::conflict={conflict_token}{scope_suffix}"

        return f"{base_key}::conflict={conflict_token}"

    def _load_pending_asset_keys(self) -> set[str]:
        try:
            rows = self._pending_query().all()
            return {
                str(row.asset_key)
                for row in rows
                if isinstance(row.asset_key, str) and row.asset_key.strip()
            }
        except Exception as exc:
            log_warning(LogTags.IDARR, f"Failed reading IDarr pending table: {exc}")
            return set()

    def _load_all_cache_rows(self, context: str) -> list[IdarrAssetCache]:
        try:
            return self._cache_query().all()
        except Exception as exc:
            log_warning(LogTags.IDARR, f"Failed reading IDarr cache rows for {context}: {exc}")
            return []

    def _load_ignored_asset_keys(self) -> set[str]:
        setting = get_setting(self.db, SETTING_MAKER_IDARR_IGNORED_TITLES)
        if not setting or not setting.value:
            return set()
        try:
            payload = json.loads(setting.value)
        except Exception:
            return set()
        if not isinstance(payload, list):
            return set()

        keys: set[str] = set()
        for item in payload:
            if not isinstance(item, dict):
                continue
            raw_key = item.get("asset_key")
            if not (isinstance(raw_key, str) and raw_key.strip()) or not self._asset_key_in_scope(raw_key):
                continue
            # Legacy id-/conflict-keyed entries load as title keys with the id kept as an alias.
            entry = normalize_idarr_ignored_entry(item)
            for key in (entry.get("asset_key"), *(entry.get("alias_keys") or [])):
                if isinstance(key, str) and key.strip():
                    keys.update(self._expand_asset_key_aliases(key))
        return keys

    def _store_asset_cache_rows(self, assets: list[dict[str, Any]]) -> None:
        aggregated: dict[str, dict[str, Any]] = {}

        for asset in assets:
            title = str(asset.get("title") or "").strip()
            asset_type = str(asset.get("type") or "").strip().lower()
            if not title or not asset_type:
                continue

            year = asset.get("year") if isinstance(asset.get("year"), int) else None
            tmdb_id = int(asset.get("tmdb_id")) if isinstance(asset.get("tmdb_id"), int) else None
            tvdb_id = int(asset.get("tvdb_id")) if isinstance(asset.get("tvdb_id"), int) else None
            imdb_id = str(asset.get("imdb_id") or "").strip() if isinstance(asset.get("imdb_id"), str) else None

            # ID-keyed by an id the file is matched by; the rest share the resolver's pending:: key so
            # it's one row, not an inferred-type row + a pending:: placeholder.
            if self._has_matching_id(asset):
                entry_type = asset_type
                key = self._asset_key(asset_type=entry_type, title=title, year=year, tmdb_id=tmdb_id, tvdb_id=tvdb_id, imdb_id=imdb_id)
            else:
                entry_type = "pending"
                key = self._asset_key(asset_type=entry_type, title=title, year=year)

            entry = aggregated.get(key)
            if not entry:
                entry = {
                    "asset_key": key,
                    "title": title,
                    "year": year,
                    # Use empty string sentinel so the second loop can fall back to
                    # existing_canonical_title from the DB when new_title was not set.
                    "canonical_title": str(asset.get("new_title") or "").strip(),
                    "canonical_year": asset.get("new_year") if isinstance(asset.get("new_year"), int) else year,
                    "asset_type": entry_type,
                    "files_type": asset_type,
                    "tmdb_id": None,
                    "tvdb_id": None,
                    "imdb_id": None,
                    "matched": False,
                    "touch_checked_at": False,
                    "filenames": set(),
                }
                aggregated[key] = entry

            incoming_canonical_title = str(asset.get("new_title") or "").strip()
            if incoming_canonical_title:
                entry["canonical_title"] = incoming_canonical_title
            if isinstance(asset.get("new_year"), int):
                entry["canonical_year"] = int(asset.get("new_year"))

            if isinstance(asset.get("tmdb_id"), int):
                entry["tmdb_id"] = int(asset["tmdb_id"])
            # Only persist tvdb_id for TV series — movies and collections do not have
            # TVDB IDs, so never write one into their cache row to prevent a stale
            # tvdb_id from being pre-filled on the next run and causing oscillation.
            if asset_type == "show" and isinstance(asset.get("tvdb_id"), int):
                entry["tvdb_id"] = int(asset["tvdb_id"])
            if isinstance(asset.get("imdb_id"), str) and str(asset.get("imdb_id") or "").startswith("tt"):
                entry["imdb_id"] = str(asset["imdb_id"])

            entry["matched"] = bool(entry["matched"] or asset.get("has_id", False))
            entry["touch_checked_at"] = bool(entry["touch_checked_at"] or asset.get("_cache_touch", False))

            file_path = asset.get("file_path")
            if file_path:
                entry["filenames"].add(str(Path(file_path).name))

        provisional_keys = {
            key: self._asset_key(
                asset_type=str(entry["asset_type"]),
                title=str(entry["title"]),
                year=entry["year"] if isinstance(entry.get("year"), int) else None,
            )
            for key, entry in aggregated.items()
        }
        # Every row the loop asks for, read in a few goes: a read apiece is most of a run that changes nothing
        rows = self._cache_rows({*aggregated, *(p for p in provisional_keys.values() if p not in aggregated)})

        def stored(asset_key: str) -> IdarrAssetCache | None:
            if asset_key in rows:
                return rows[asset_key]
            return self._cache_query().filter(IdarrAssetCache.asset_key == asset_key).first()

        for key, entry in aggregated.items():
            row = stored(key)

            touch_checked_at = bool(entry.get("touch_checked_at", False))

            # Fold a matching provisional row into this ID row and delete it (even if the ID row
            # exists), unless that provisional key is a live entry this run.
            provisional_row: IdarrAssetCache | None = None
            provisional_key = provisional_keys[key]
            if key != provisional_key and provisional_key not in aggregated:
                provisional_row = stored(provisional_key)

            incoming_title = str(entry["title"])
            incoming_year = entry["year"] if isinstance(entry.get("year"), int) else None
            incoming_asset_type = str(entry["asset_type"])
            incoming_tmdb_id = entry["tmdb_id"] if isinstance(entry.get("tmdb_id"), int) else None
            incoming_tvdb_id = entry["tvdb_id"] if isinstance(entry.get("tvdb_id"), int) else None
            incoming_imdb_id = entry["imdb_id"] if isinstance(entry.get("imdb_id"), str) else None

            # Reconcile a pre-existing row for the same item under a different id key (id-type
            # transition). Match a secondary id only when the predecessor lacks the higher one.
            predecessor_payload: dict[str, Any] = {}
            predecessor_rows: list[IdarrAssetCache] = []
            if row is None and provisional_row is None:
                _id_clauses = []
                if incoming_tmdb_id is not None:
                    _id_clauses.append(IdarrAssetCache.tmdb_id == incoming_tmdb_id)
                if incoming_tvdb_id is not None:
                    _id_clauses.append(and_(IdarrAssetCache.tmdb_id.is_(None), IdarrAssetCache.tvdb_id == incoming_tvdb_id))
                if incoming_imdb_id:
                    _id_clauses.append(and_(IdarrAssetCache.tmdb_id.is_(None), IdarrAssetCache.tvdb_id.is_(None), IdarrAssetCache.imdb_id == incoming_imdb_id))
                if _id_clauses:
                    predecessor_rows = (
                        self._cache_query()
                        .filter(
                            IdarrAssetCache.asset_key != key,
                            IdarrAssetCache.asset_type == incoming_asset_type,
                            or_(*_id_clauses),
                        )
                        .all()
                    )
                    for _pred in predecessor_rows:
                        if isinstance(_pred.payload_json, str) and _pred.payload_json.strip():
                            try:
                                _parsed_pred = json.loads(_pred.payload_json)
                                if isinstance(_parsed_pred, dict):
                                    predecessor_payload = _parsed_pred
                                    break
                            except Exception:
                                predecessor_payload = {}

            resolved_title = incoming_title
            resolved_year = incoming_year
            # Defer canonical_title resolution until after existing_payload is loaded
            # so we can fall back to the preserved existing value (e.g. from a prior
            # manual resolve) when the current run's TMDB enrichment didn't set new_title.
            resolved_canonical_title = str(entry.get("canonical_title") or incoming_title).strip() or incoming_title
            resolved_canonical_year = entry.get("canonical_year") if isinstance(entry.get("canonical_year"), int) else incoming_year
            resolved_asset_type = incoming_asset_type
            resolved_tmdb_id = incoming_tmdb_id
            resolved_tvdb_id = incoming_tvdb_id
            resolved_imdb_id = incoming_imdb_id

            existing_payload: dict[str, Any] = {}
            _payload_source = row if row is not None else provisional_row
            if _payload_source and isinstance(_payload_source.payload_json, str) and _payload_source.payload_json.strip():
                try:
                    parsed = json.loads(_payload_source.payload_json)
                    if isinstance(parsed, dict):
                        existing_payload = parsed
                except Exception:
                    existing_payload = {}

            existing_canonical_title = str(existing_payload.get("canonical_title") or "").strip()
            existing_canonical_year = existing_payload.get("canonical_year") if isinstance(existing_payload.get("canonical_year"), int) else None

            # If the current run did not determine a new_title (entry["canonical_title"] is
            # empty) but the DB already has a good canonical_title (e.g. stored during a
            # manual resolve), preserve it instead of overwriting with the raw dirty title. Fall
            # back to a renamed-from predecessor row's canonical_title when this row is brand new.
            if not str(entry.get("canonical_title") or "").strip():
                _fallback_canonical = existing_canonical_title or str(predecessor_payload.get("canonical_title") or "").strip()
                if _fallback_canonical:
                    resolved_canonical_title = _fallback_canonical

            if row:
                identity_diffs = {
                    "title": (normalize_cache_key(str(row.title or "")), normalize_cache_key(incoming_title)),
                    "year": (row.year if isinstance(row.year, int) else None, incoming_year),
                    "asset_type": (str(row.asset_type or ""), incoming_asset_type),
                    "tmdb_id": (row.tmdb_id if isinstance(row.tmdb_id, int) else None, incoming_tmdb_id),
                    "tvdb_id": (row.tvdb_id if isinstance(row.tvdb_id, int) else None, incoming_tvdb_id),
                    "imdb_id": (row.imdb_id if isinstance(row.imdb_id, str) else None, incoming_imdb_id),
                }
                changed_identity = any(before != after for before, after in identity_diffs.values())

                existing_checked_at = row.last_checked_at or row.updated_at
                incoming_is_newer = bool(entry.get("touch_checked_at", False)) or existing_checked_at is None

                # Detect a year-only drift where all IDs are stable — this means TMDB
                # updated their release year for the same item (e.g. after a cache clear
                # and re-run). Trust the incoming year and let it self-heal rather than
                # freezing the stale stored value forever.
                year_only_tmdb_drift = (
                    changed_identity
                    and identity_diffs["year"][0] != identity_diffs["year"][1]
                    and identity_diffs["title"][0] == identity_diffs["title"][1]
                    and identity_diffs["asset_type"][0] == identity_diffs["asset_type"][1]
                    and identity_diffs["tmdb_id"][0] is not None
                    and identity_diffs["tmdb_id"][0] == identity_diffs["tmdb_id"][1]
                    and identity_diffs["tvdb_id"][0] == identity_diffs["tvdb_id"][1]
                    and identity_diffs["imdb_id"][0] == identity_diffs["imdb_id"][1]
                )

                if changed_identity and not incoming_is_newer and not year_only_tmdb_drift:
                    resolved_title = str(row.title or incoming_title)
                    resolved_year = row.year if isinstance(row.year, int) else incoming_year
                    resolved_canonical_title = existing_canonical_title or resolved_title
                    resolved_canonical_year = existing_canonical_year if isinstance(existing_canonical_year, int) else resolved_year
                    resolved_asset_type = str(row.asset_type or incoming_asset_type)
                    resolved_tmdb_id = row.tmdb_id if isinstance(row.tmdb_id, int) else incoming_tmdb_id
                    resolved_tvdb_id = row.tvdb_id if isinstance(row.tvdb_id, int) else incoming_tvdb_id
                    resolved_imdb_id = row.imdb_id if isinstance(row.imdb_id, str) else incoming_imdb_id

                    # Kept the stored identity; name the item, the disagreeing field(s), and the
                    # offending file(s) so a bad on-disk id tag is identifiable (not just a key).
                    if bool(app_settings.debug):
                        _raw = {
                            "title": (row.title, incoming_title),
                            "year": (row.year, incoming_year),
                            "asset_type": (row.asset_type, incoming_asset_type),
                            "tmdb_id": (row.tmdb_id, incoming_tmdb_id),
                            "tvdb_id": (row.tvdb_id, incoming_tvdb_id),
                            "imdb_id": (row.imdb_id, incoming_imdb_id),
                        }
                        _diffs = ", ".join(
                            f"{_f} kept {_k!r} vs incoming {_i!r}"
                            for _f, (_k, _i) in _raw.items()
                            if identity_diffs[_f][0] != identity_diffs[_f][1]
                        )
                        _files = sorted(str(_n) for _n in entry.get("filenames", set()))
                        _files_str = ", ".join(_files[:4]) + (f" (+{len(_files) - 4} more)" if len(_files) > 4 else "")
                        log_info(
                            LogTags.IDARR,
                            f"Cache identity conflict — kept existing for “{row.title}” ({row.year}) "
                            f"{{tmdb-{row.tmdb_id}}}: {_diffs}"
                            + (f" | file(s): {_files_str}" if _files_str else ""),
                        )

            existing_current = existing_payload.get("current_filenames")
            existing_original = existing_payload.get("original_filenames")
            existing_history = existing_payload.get("rename_history")
            existing_status = str(existing_payload.get("status") or "").strip().lower()

            current_filenames = {
                str(name)
                for name in entry.get("filenames", set())
                if isinstance(name, str) and name.strip()
            }
            if isinstance(existing_current, list):
                current_filenames.update(str(name) for name in existing_current if isinstance(name, str) and name.strip())

            original_filenames = set(current_filenames)
            if isinstance(existing_original, list):
                original_filenames.update(str(name) for name in existing_original if isinstance(name, str) and name.strip())

            payload_status = existing_status if existing_status == "ignored" else ("found" if bool(entry["matched"]) else "not_found")

            if resolved_asset_type == "collection":
                if resolved_canonical_title:
                    resolved_title = resolved_canonical_title
                if isinstance(resolved_canonical_year, int):
                    resolved_year = resolved_canonical_year

            # Store the canonical title/year on resolved rows, not the raw filename title.
            _resolved_has_id = resolved_tmdb_id is not None or resolved_tvdb_id is not None or bool(resolved_imdb_id)
            if _resolved_has_id and resolved_canonical_title:
                resolved_title = resolved_canonical_title
                if isinstance(resolved_canonical_year, int):
                    resolved_year = resolved_canonical_year

            cache_payload = {
                "title": resolved_title,
                "year": resolved_year,
                "canonical_title": resolved_canonical_title,
                "canonical_year": resolved_canonical_year,
                "type": resolved_asset_type,
                "tmdb_id": resolved_tmdb_id,
                "tvdb_id": resolved_tvdb_id,
                "imdb_id": resolved_imdb_id,
                "current_filenames": sorted(current_filenames),
                "original_filenames": sorted(original_filenames),
                "rename_history": self._compact_rename_history(existing_history),
                "status": payload_status,
                # Preserve resolve-workflow metadata so the enrichment step can detect
                # manually-resolved items that are still missing a canonical title. Fall back to a
                # renamed-from predecessor row so the audit trail survives a wholesale title re-key.
                "resolved_manually": existing_payload.get("resolved_manually") or predecessor_payload.get("resolved_manually") or None,
                "last_resolved_at": existing_payload.get("last_resolved_at") or predecessor_payload.get("last_resolved_at") or None,
                "resolution_history": existing_payload.get("resolution_history") or predecessor_payload.get("resolution_history") or None,
                "pending_entry": existing_payload.get("pending_entry") or None,
                "candidate_reviews": existing_payload.get("candidate_reviews") or predecessor_payload.get("candidate_reviews") or None,
                "pending_reason": existing_payload.get("pending_reason") or None,
            }
            if resolved_asset_type == "pending":
                cache_payload["files_type"] = entry["files_type"]  # the type a resolve by hand saves it as when none is picked

            upserted = upsert_idarr_asset_cache(
                self.db,
                asset_key=key,
                title=resolved_title,
                year=resolved_year,
                asset_type=resolved_asset_type,
                tmdb_id=resolved_tmdb_id,
                tvdb_id=resolved_tvdb_id,
                imdb_id=resolved_imdb_id,
                matched=bool(entry.get("matched", False)),
                payload_json=json.dumps(cache_payload),
                touch_checked_at=touch_checked_at,
                existing=row,
            )

            # Delete the absorbed provisional (and its pending match); inherit its freshness only
            # if this ID row had none.
            if provisional_row is not None:
                self._pending_query().filter(IdarrPendingMatch.asset_key == provisional_key).delete(synchronize_session=False)
                self.db.delete(provisional_row)
                self._pending_resolved_mid_run += 1
                if not touch_checked_at and upserted.last_checked_at is None and provisional_row.last_checked_at is not None:
                    upserted.last_checked_at = provisional_row.last_checked_at

            # Remove any stale inferred-type twin (e.g. collection::) of this pending:: row.
            if resolved_asset_type == "pending":
                _twin_keys = [
                    self._asset_key(asset_type=_t, title=resolved_title, year=resolved_year)
                    for _t in TITLE_TYPES
                ]
                _twin_keys = [k for k in _twin_keys if k != key]
                if _twin_keys:
                    self._cache_query().filter(
                        IdarrAssetCache.asset_key.in_(_twin_keys),
                        IdarrAssetCache.matched.is_(False),
                    ).delete(synchronize_session=False)
                    for _twin in _twin_keys:  # gone from the table or not: the next ask reads it
                        rows.pop(_twin, None)

            # Collapse same-item predecessor rows (id-type transition); inherit freshness if we did
            # no lookup, then delete each orphan unless its file is still scanned this run.
            for _pred in predecessor_rows:
                if _pred.asset_key == key or _pred.asset_key in aggregated:
                    continue
                if (
                    not touch_checked_at
                    and upserted.last_checked_at is None
                    and _pred.last_checked_at is not None
                ):
                    upserted.last_checked_at = _pred.last_checked_at
                self._pending_query().filter(IdarrPendingMatch.asset_key == _pred.asset_key).delete(synchronize_session=False)
                self.db.delete(_pred)

    def _prune_inactive_cache_keys_for_source(self, source_dir: Path, active_keys: set[str], *, in_subfolders: bool) -> dict[str, int]:
        # An artwork drive keeps its files in subfolders, a poster folder at its top.
        listed = iter_file_entries(source_dir) if in_subfolders else iter_file_entries(source_dir, recursive=False, strict=True)
        source_files = {entry.name for entry in listed if not entry.name.startswith(".")}
        if not source_files:
            return {"removed_cache": 0, "removed_pending": 0}

        rows = self._load_all_cache_rows("inactive prune")
        if not rows:
            return {"removed_cache": 0, "removed_pending": 0}
        keys_to_remove: set[str] = set()
        removed_labels: list[str] = []

        for row in rows:
            if not isinstance(row.asset_key, str) or not row.asset_key.strip():
                continue
            asset_key = str(row.asset_key)
            if asset_key in active_keys:
                continue

            payload: dict[str, Any] = {}
            if isinstance(row.payload_json, str) and row.payload_json.strip():
                try:
                    parsed = json.loads(row.payload_json)
                    if isinstance(parsed, dict):
                        payload = parsed
                except Exception:
                    payload = {}

            filenames = set()
            for field_name in ("current_filenames", "original_filenames"):
                field_value = payload.get(field_name)
                if isinstance(field_value, list):
                    for value in field_value:
                        if isinstance(value, str) and value.strip():
                            filenames.add(Path(value).name)

            if filenames and filenames & source_files:
                keys_to_remove.add(asset_key)
                removed_labels.append(self._format_pending_row_label(row))

        if not keys_to_remove:
            return {"removed_cache": 0, "removed_pending": 0}

        removed_cache = (
            self._cache_query()
            .filter(IdarrAssetCache.asset_key.in_(list(keys_to_remove)))
            .delete(synchronize_session=False)
        )
        removed_pending = (
            self._pending_query()
            .filter(IdarrPendingMatch.asset_key.in_(list(keys_to_remove)))
            .delete(synchronize_session=False)
        )

        log_info(
            LogTags.IDARR,
            f"Inactive cache prune complete for source: removed_cache={int(removed_cache or 0)}, removed_pending={int(removed_pending or 0)}",
            removed_cache=int(removed_cache or 0),
            removed_pending=int(removed_pending or 0),
        )
        for label in removed_labels[:25]:
            log_info(LogTags.IDARR, f"• Inactive cache entry removed: {label}")
        if len(removed_labels) > 25:
            log_info(LogTags.IDARR, f"Additional inactive cache entries removed: {len(removed_labels) - 25}")

        return {
            "removed_cache": int(removed_cache or 0),
            "removed_pending": int(removed_pending or 0),
        }

    def _trim_cache_filenames_to_disk(self, disk_filenames: set[str]) -> int:
        """Drop current_filenames entries no longer on disk (a full scan is the authoritative
        on-disk set). original_filenames is left as the audit trail. Returns rows changed."""
        if not disk_filenames:
            return 0
        trimmed_rows = 0
        for row in self._cache_query().all():
            if not isinstance(row.payload_json, str) or not row.payload_json.strip():
                continue
            try:
                payload = json.loads(row.payload_json)
            except Exception:
                continue
            if not isinstance(payload, dict):
                continue
            current = payload.get("current_filenames")
            if not isinstance(current, list) or not current:
                continue
            kept = [f for f in current if isinstance(f, str) and Path(f).name in disk_filenames]
            if len(kept) != len(current):
                payload["current_filenames"] = kept
                row.payload_json = json.dumps(payload)
                trimmed_rows += 1
        return trimmed_rows

    def _prune_duplicate_id_rows(self) -> int:
        """Remove non-canonical rows that duplicate a canonical id-keyed row (same type+id in
        scope). Keeps the id-keyed row; leaves groups with no id-keyed row alone. Full runs only."""
        groups: dict[tuple, list[IdarrAssetCache]] = {}
        for row in self._cache_query().all():
            if not isinstance(row.asset_key, str) or not row.asset_key.strip():
                continue
            if isinstance(row.tmdb_id, int):
                gid: tuple = ("tmdb", int(row.tmdb_id))
            elif isinstance(row.tvdb_id, int):
                gid = ("tvdb", int(row.tvdb_id))
            elif isinstance(row.imdb_id, str) and row.imdb_id.strip():
                gid = ("imdb", row.imdb_id.strip())
            else:
                continue
            groups.setdefault((str(row.asset_type or "").strip().lower(), gid), []).append(row)

        removed = 0
        for (_atype, (idkind, idval)), grp in groups.items():
            if len(grp) < 2:
                continue
            marker = f"::{idkind}={idval}"
            keeper = next((r for r in grp if marker in str(r.asset_key)), None)
            if keeper is None:
                continue  # no canonical id-keyed row yet — leave for natural promotion
            for r in grp:
                if r.asset_key == keeper.asset_key:
                    continue
                self._pending_query().filter(IdarrPendingMatch.asset_key == r.asset_key).delete(synchronize_session=False)
                self.db.delete(r)
                removed += 1
        return removed

    def _heal_cross_type_title_collisions(self) -> int:
        """Force re-verify cache rows poisoned by a cross-media-type tmdb collision by clearing
        their freshness, so the next enrichment re-checks them against TMDB and corrects the title.

        Signature: two rows share a tmdb id but have different *known* asset types and the *same*
        title. TMDB ids are namespaced per media type, so a movie and a series sharing a numeric id
        is normal (movie 4599 "Raising Helen" vs tv 4599 "Yes, Dear") — but the same *title* across
        those two types only happens when one row inherited the other's title. We can't tell which
        without TMDB, so clear both; each re-verifies under its own type. Once corrected their titles
        differ and nothing is found. Full runs only."""
        by_tmdb: dict[int, list[IdarrAssetCache]] = {}
        for row in self._cache_query().all():
            if isinstance(row.tmdb_id, int):
                by_tmdb.setdefault(int(row.tmdb_id), []).append(row)

        cleared = 0
        for rows in by_tmdb.values():
            if len(rows) < 2:
                continue
            tagged = [
                (self._normalize_asset_type(r.asset_type),
                 self._normalize_with_aliases(str(r.title or "").strip()), r)
                for r in rows
            ]
            for a_type, a_title, a_row in tagged:
                if not a_type or not a_title or a_row.last_checked_at is None:
                    continue
                if any(b_type and b_type != a_type and b_title == a_title
                       for b_type, b_title, b_row in tagged if b_row is not a_row):
                    a_row.last_checked_at = None
                    cleared += 1
        return cleared

    def _prune_orphaned_unmatched_rows(self) -> int:
        """Delete dead unmatched rows: not matched, no id, no current filenames, no pending match,
        and not ignored/dismissed. Full runs only."""
        pending_keys = {
            str(r.asset_key)
            for r in self._pending_query().all()
            if isinstance(r.asset_key, str) and r.asset_key.strip()
        }
        removed = 0
        for row in self._cache_query().all():
            if not isinstance(row.asset_key, str) or not row.asset_key.strip():
                continue
            if row.matched:
                continue
            if isinstance(row.tmdb_id, int) or isinstance(row.tvdb_id, int) or (isinstance(row.imdb_id, str) and row.imdb_id.strip()):
                continue
            if row.asset_key in pending_keys:
                continue
            payload: dict[str, Any] = {}
            if isinstance(row.payload_json, str) and row.payload_json.strip():
                try:
                    parsed = json.loads(row.payload_json)
                    if isinstance(parsed, dict):
                        payload = parsed
                except Exception:
                    payload = {}
            if str(payload.get("status") or "").strip().lower() in ("ignored", "dismissed"):
                continue
            current = payload.get("current_filenames")
            if isinstance(current, list) and any(isinstance(f, str) and f.strip() for f in current):
                continue
            self.db.delete(row)
            removed += 1
        return removed

    @staticmethod
    def _format_pending_row_label(row: Any) -> str:
        """Human-readable ``Title (Year) [type]`` label for a pending/cache row, used
        when logging which items were pruned or cleared."""
        title = str(getattr(row, "title", "") or "").strip() or "unknown"
        year = getattr(row, "year", None)
        asset_type = str(getattr(row, "asset_type", "") or "").strip()
        year_label = str(year) if isinstance(year, int) else "None"
        type_suffix = f" [{asset_type}]" if asset_type else ""
        return f"{title} ({year_label}){type_suffix}"

    def _prune_orphaned_pending_cache_rows(self) -> int:
        """Delete ``pending::``-typed placeholder cache rows that have no backing
        pending-match row.

        Unmatched items are stored as a ``pending::``-keyed cache row alongside their
        ``idarr_pending_matches`` entry. When the item is resolved, resolution writes the
        data under the real-type/ID key and removes the pending-match row; when it is
        cleared or goes stale the pending-match row is dropped too. In both cases the
        ``pending::`` cache row can be left dangling. Reconcile against the live
        pending-match table (scope-aware via ``_cache_query``/``_pending_query``).
        """
        cache_rows = self._cache_query().filter(IdarrAssetCache.asset_key.like("pending::%")).all()
        if not cache_rows:
            return 0

        live_pending_keys = {
            str(row.asset_key)
            for row in self._pending_query().all()
            if isinstance(row.asset_key, str) and row.asset_key.strip()
        }

        removed = 0
        removed_labels: list[str] = []
        for row in cache_rows:
            if not isinstance(row.asset_key, str) or row.asset_key in live_pending_keys:
                continue
            removed_labels.append(self._format_pending_row_label(row))
            self.db.delete(row)
            removed += 1

        if removed:
            self.db.commit()
            log_info(
                LogTags.IDARR,
                f"Pruned {removed} orphaned pending cache row(s) with no active pending match",
                removed_orphaned_pending=removed,
            )
            for label in removed_labels:
                log_info(LogTags.IDARR, f"• Orphaned pending cache row removed: {label}")
        return removed

    def _store_pending_assets(
        self,
        unmatched_assets: list[dict[str, Any]],
        scoped_asset_keys: set[str] | None = None,
    ) -> None:
        payload: list[dict[str, Any]] = []
        for item in unmatched_assets:
            title = str(item.get("title") or "").strip()
            asset_type = str(item.get("type") or "").strip().lower()
            if not title or not asset_type:
                continue

            pending_reason_raw = str(item.get("pending_reason") or item.get("match_reason") or "").strip().lower()
            pending_reason = ""
            if pending_reason_raw in {
                "rename_conflict",
                "in_place_conflict_kept_existing",
                # archived_older_existing_renamed_newer_incoming is intentionally excluded:
                # it represents a successful replacement (newer poster won) and needs no review.
                "archived_older_incoming_kept_newer_existing",
                "in_place_conflict_archive_failed",
                "in_place_conflict_rename_failed_after_archive",
            }:
                pending_reason = "rename_conflict"
            elif pending_reason_raw in {"low_confidence_alternate", "review_required_low_confidence_alternate"}:
                pending_reason = "low_confidence_alternate"

            raw_conflict_files = item.get("conflict_files")
            raw_conflict_file_paths = item.get("conflict_file_paths")
            raw_conflict_file_tracked = item.get("conflict_file_tracked")
            payload.append(
                {
                    "title": title,
                    "year": item.get("year") if isinstance(item.get("year"), int) else None,
                    "type": asset_type,
                    "pending_reason": pending_reason,
                    "source_path": str(item.get("source_path") or "").strip() or None,
                    "conflict_files": raw_conflict_files if isinstance(raw_conflict_files, list) else None,
                    "conflict_file_paths": raw_conflict_file_paths if isinstance(raw_conflict_file_paths, list) else None,
                    "conflict_file_tracked": raw_conflict_file_tracked if isinstance(raw_conflict_file_tracked, list) else None,
                    "conflict_target_name": str(item.get("conflict_target_name") or "").strip() or None,
                }
            )

        desired_keys: set[str] = set()
        for item in payload:
            key = self._pending_asset_key(
                asset_type=str(item.get("type") or ""),
                title=str(item.get("title") or ""),
                year=item.get("year") if isinstance(item.get("year"), int) else None,
                pending_reason=str(item.get("pending_reason") or ""),
                source_path=str(item.get("source_path") or ""),
            )
            desired_keys.add(key)
            upsert_idarr_pending_match(
                self.db,
                asset_key=key,
                title=str(item.get("title") or ""),
                year=item.get("year") if isinstance(item.get("year"), int) else None,
                asset_type=str(item.get("type") or "").lower(),
            )

            cache_row = self._cache_query().filter(IdarrAssetCache.asset_key == key).first()
            cache_payload: dict[str, Any] = {}
            if cache_row and isinstance(cache_row.payload_json, str) and cache_row.payload_json.strip():
                try:
                    parsed = json.loads(cache_row.payload_json)
                    if isinstance(parsed, dict):
                        cache_payload = parsed
                except Exception:
                    cache_payload = {}

            source_path_str = str(item.get("source_path") or "").strip()
            if source_path_str and not cache_payload.get("current_filenames"):
                filename = Path(source_path_str).name
                if filename:
                    cache_payload["current_filenames"] = [filename]

            pending_entry = make_pending_entry_payload(
                title=str(item.get("title") or ""),
                year=item.get("year") if isinstance(item.get("year"), int) else None,
                files=(
                    source_path_str
                    or cache_payload.get("current_filenames")
                    or cache_payload.get("original_filenames")
                    or cache_payload.get("files")
                ),
            )
            pending_reason = str(item.get("pending_reason") or "").strip().lower()
            if pending_reason:
                cache_payload["pending_reason"] = pending_reason
                pending_entry["reason"] = pending_reason
            else:
                cache_payload.pop("pending_reason", None)
                pending_entry.pop("reason", None)
            conflict_files = item.get("conflict_files")
            if isinstance(conflict_files, list) and conflict_files:
                cache_payload["conflict_files"] = [str(f) for f in conflict_files if f]
            else:
                cache_payload.pop("conflict_files", None)
            conflict_file_paths = item.get("conflict_file_paths")
            if isinstance(conflict_file_paths, list) and conflict_file_paths:
                cache_payload["conflict_file_paths"] = [str(p) for p in conflict_file_paths if p]
            else:
                cache_payload.pop("conflict_file_paths", None)
            conflict_file_tracked = item.get("conflict_file_tracked")
            if isinstance(conflict_file_tracked, list) and conflict_file_tracked:
                cache_payload["conflict_file_tracked"] = [bool(t) for t in conflict_file_tracked]
            else:
                cache_payload.pop("conflict_file_tracked", None)
            conflict_target_name = str(item.get("conflict_target_name") or "").strip()
            if conflict_target_name:
                cache_payload["conflict_target_name"] = conflict_target_name
            else:
                cache_payload.pop("conflict_target_name", None)
            cache_payload["pending_entry"] = pending_entry
            if not str(cache_payload.get("status") or "").strip():
                cache_payload["status"] = "not_found"

            upsert_idarr_asset_cache(
                self.db,
                asset_key=key,
                title=str(item.get("title") or ""),
                year=item.get("year") if isinstance(item.get("year"), int) else None,
                asset_type=str(item.get("type") or "").lower(),
                tmdb_id=cache_row.tmdb_id if cache_row and isinstance(cache_row.tmdb_id, int) else None,
                tvdb_id=cache_row.tvdb_id if cache_row and isinstance(cache_row.tvdb_id, int) else None,
                imdb_id=cache_row.imdb_id if cache_row and isinstance(cache_row.imdb_id, str) else None,
                matched=bool(cache_row.matched) if cache_row else False,
                payload_json=json.dumps(cache_payload),
                touch_checked_at=False,
            )

        existing_rows = self._pending_query().all()
        if scoped_asset_keys is not None:
            existing_rows = [
                row
                for row in existing_rows
                if isinstance(row.asset_key, str) and row.asset_key in scoped_asset_keys
            ]
        existing_keys = [str(row.asset_key) for row in existing_rows if isinstance(row.asset_key, str) and row.asset_key not in desired_keys]
        resolved_cache_keys: set[str] = set()
        unresolved_cache_keys: set[str] = set()
        manually_reviewed_keys: set[str] = set()
        if existing_keys:
            cache_rows = self._cache_query().filter(IdarrAssetCache.asset_key.in_(existing_keys)).all()
            for row in cache_rows:
                if not isinstance(row.asset_key, str):
                    continue
                key = str(row.asset_key)

                is_resolved = bool(
                    row.matched
                    or isinstance(row.tmdb_id, int)
                    or isinstance(row.tvdb_id, int)
                    or (isinstance(row.imdb_id, str) and row.imdb_id.strip())
                )

                payload: dict[str, Any] = {}
                if isinstance(row.payload_json, str) and row.payload_json.strip():
                    try:
                        parsed = json.loads(row.payload_json)
                        if isinstance(parsed, dict):
                            payload = parsed
                    except Exception:
                        payload = {}

                status = str(payload.get("status") or "").strip().lower()
                is_unresolved = not is_resolved and status in {"", "not_found", "tmdb_removed"}

                if payload.get("pending_status"):
                    manually_reviewed_keys.add(key)

                if is_resolved:
                    resolved_cache_keys.add(key)
                elif is_unresolved:
                    unresolved_cache_keys.add(key)

        is_targeted_run = scoped_asset_keys is not None
        removed_resolved = 0
        removed_stale = 0
        removed_resolved_items: list[str] = []
        removed_stale_items: list[str] = []
        def _drop_pending_placeholder(asset_key: Any) -> None:
            if isinstance(asset_key, str) and asset_key.startswith("pending::"):
                self._cache_query().filter(IdarrAssetCache.asset_key == asset_key).delete(synchronize_session=False)

        for row in existing_rows:
            if row.asset_key in desired_keys:
                continue
            if isinstance(row.asset_key, str) and row.asset_key in resolved_cache_keys:
                # Rows the user manually resolved stay in the reviewed list until the
                # next full run — targeted single-file renames must not clear them.
                if is_targeted_run and row.asset_key in manually_reviewed_keys:
                    continue
                self.db.delete(row)
                _drop_pending_placeholder(row.asset_key)
                removed_resolved += 1
                removed_resolved_items.append(self._format_pending_row_label(row))
                continue
            if isinstance(row.asset_key, str) and row.asset_key not in unresolved_cache_keys:
                self.db.delete(row)
                _drop_pending_placeholder(row.asset_key)
                removed_stale += 1
                removed_stale_items.append(self._format_pending_row_label(row))

        # Drop conflict-keyed rows not re-created as a live conflict this run (full runs only).
        removed_conflict = 0
        if not is_targeted_run:
            removed_conflict = self._prune_stale_conflict_cache_rows(desired_keys)

        self.db.commit()
        removed_resolved_total = removed_resolved + self._pending_resolved_mid_run
        log_info(
            LogTags.IDARR,
            f"Pending matches updated: active={self._pending_query().count()}, unresolved_this_run={len(payload)}, removed_resolved={removed_resolved_total}, removed_stale={removed_stale}, removed_conflict={removed_conflict}",
            pending_count=len(payload),
            removed_resolved=removed_resolved_total,
            removed_resolved_mid_run=self._pending_resolved_mid_run,
            removed_stale=removed_stale,
            removed_conflict=removed_conflict,
        )
        for label in removed_resolved_items:
            log_info(LogTags.IDARR, f"• Pending match removed (resolved): {label}")
        for label in removed_stale_items:
            log_info(LogTags.IDARR, f"• Pending match removed (stale, no longer on disk): {label}")

    def _prune_stale_conflict_cache_rows(self, desired_keys: set[str]) -> int:
        """Delete conflict-keyed rows not in desired_keys (this run's live conflicts). Returns the
        count removed. Full (non-targeted) runs only."""
        stale_keys = [
            str(row.asset_key)
            for row in self._cache_query().filter(IdarrAssetCache.asset_key.like("%::conflict=%")).all()
            if isinstance(row.asset_key, str) and row.asset_key not in desired_keys
        ]
        if not stale_keys:
            return 0
        self._cache_query().filter(IdarrAssetCache.asset_key.in_(stale_keys)).delete(synchronize_session=False)
        self._pending_query().filter(IdarrPendingMatch.asset_key.in_(stale_keys)).delete(synchronize_session=False)
        return len(stale_keys)

    def _collect_conflict_pending_assets(
        self,
        *,
        assets: list[dict[str, Any]],
        conflict_rows: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        if not conflict_rows:
            return []

        asset_by_source_path: dict[str, dict[str, Any]] = {}
        for asset in assets:
            file_path = asset.get("file_path")
            if not isinstance(file_path, Path):
                continue
            path_text = str(file_path)
            asset_by_source_path[path_text] = asset
            resolved_path_text: str | None = None
            try:
                resolved_path_text = str(file_path.resolve())
            except Exception:
                resolved_path_text = None
            if resolved_path_text:
                asset_by_source_path[resolved_path_text] = asset

        conflict_assets: list[dict[str, Any]] = []
        seen_keys: set[str] = set()

        for row in conflict_rows:
            if not isinstance(row, dict):
                continue

            resolution = str(row.get("resolution") or "")

            # A successfully resolved replacement is NOT a conflict that needs review.
            if resolution == "archived_older_existing_renamed_newer_incoming":
                continue

            # Intra-batch conflict: multiple source files → same target filename.
            # Build one pending entry covering all the conflicting files.
            if resolution == "intra_batch_filename_conflict":
                raw_source_paths = row.get("source_paths")
                source_paths_list = raw_source_paths if isinstance(raw_source_paths, list) else []
                if not source_paths_list:
                    sp = str(row.get("source_path") or "").strip()
                    if sp:
                        source_paths_list = [sp]
                if not source_paths_list:
                    continue

                matched_asset = None
                for sp in source_paths_list:
                    matched_asset = asset_by_source_path.get(sp)
                    if matched_asset is None:
                        try:
                            matched_asset = asset_by_source_path.get(str(Path(sp).resolve()))
                        except Exception:
                            pass
                    if matched_asset is not None:
                        break
                if matched_asset is None:
                    continue

                title = str(matched_asset.get("title") or "").strip()
                asset_type = str(matched_asset.get("type") or "").strip().lower()
                year = matched_asset.get("year") if isinstance(matched_asset.get("year"), int) else None
                if not title or not asset_type:
                    continue

                dedupe_key = self._pending_asset_key(
                    asset_type=asset_type,
                    title=title,
                    year=year,
                    pending_reason="rename_conflict",
                    source_path=source_paths_list[0],
                )
                if dedupe_key in seen_keys:
                    continue
                seen_keys.add(dedupe_key)

                # Build names/paths/tracked together, index-aligned (tracked = "old", new = "new").
                conflict_file_names: list[str] = []
                conflict_file_paths: list[str] = []
                conflict_file_tracked: list[bool] = []
                for sp in source_paths_list:
                    if not sp:
                        continue
                    matched = asset_by_source_path.get(sp)
                    if matched is None:
                        try:
                            matched = asset_by_source_path.get(str(Path(sp).resolve()))
                        except Exception:
                            matched = None
                    conflict_file_names.append(Path(sp).name)
                    conflict_file_paths.append(str(sp))
                    conflict_file_tracked.append(bool(matched.get("_previously_tracked")) if matched else False)
                conflict_assets.append(
                    {
                        "title": title,
                        "year": year,
                        "type": asset_type,
                        "match_reason": "rename_conflict",
                        "pending_reason": "rename_conflict",
                        "source_path": source_paths_list[0],
                        "conflict_files": conflict_file_names,
                        "conflict_file_paths": conflict_file_paths,
                        "conflict_file_tracked": conflict_file_tracked,
                        # The corrected name every file resolves to — lets the UI flag which
                        # file's on-disk id tags are the wrong ones.
                        "conflict_target_name": Path(str(row.get("target_path") or "")).name or None,
                    }
                )
                continue

            source_path = str(row.get("source_path") or "").strip()
            if not source_path:
                continue

            matched_asset = asset_by_source_path.get(source_path)
            if matched_asset is None:
                try:
                    matched_asset = asset_by_source_path.get(str(Path(source_path).resolve()))
                except Exception:
                    matched_asset = None
            if matched_asset is None:
                continue

            # Label the picker by the canonical (matched) title, not the dirty parsed name.
            title = str(matched_asset.get("new_title") or matched_asset.get("title") or "").strip()
            asset_type = str(matched_asset.get("type") or "").strip().lower()
            year = matched_asset.get("new_year") if isinstance(matched_asset.get("new_year"), int) else (
                matched_asset.get("year") if isinstance(matched_asset.get("year"), int) else None
            )
            if not title or not asset_type:
                continue

            dedupe_key = self._pending_asset_key(
                asset_type=asset_type,
                title=title,
                year=year,
                pending_reason="rename_conflict",
                source_path=source_path,
            )
            if dedupe_key in seen_keys:
                continue
            seen_keys.add(dedupe_key)

            conflict_entry: dict[str, Any] = {
                "title": title,
                "year": year,
                "type": asset_type,
                "match_reason": "rename_conflict",
                "pending_reason": "rename_conflict",
                "source_path": source_path,
            }

            # If the existing target is still on disk, build a two-file picker (existing = old,
            # incoming = new) so the user chooses which to keep.
            target_path = str(row.get("target_path") or "").strip()
            existing_name = Path(target_path).name if target_path else ""
            incoming_name = Path(source_path).name
            target_exists = False
            if target_path:
                try:
                    target_exists = Path(target_path).is_file()
                except Exception:
                    target_exists = False
            if target_exists and existing_name and incoming_name:
                conflict_entry["conflict_files"] = [existing_name, incoming_name]
                conflict_entry["conflict_file_paths"] = [target_path, source_path]
                conflict_entry["conflict_file_tracked"] = [
                    True,
                    bool(matched_asset.get("_previously_tracked")),
                ]

            conflict_assets.append(conflict_entry)

        return conflict_assets

    def _sync_ignore_and_pending(self, ignored_asset_keys: set[str]) -> dict[str, int]:
        removed_pending = 0
        marked_ignored = 0
        restored_pending = 0
        unignored_reactivated = 0

        pending_rows = self._pending_query().all()
        current_pending_keys = {
            str(row.asset_key)
            for row in pending_rows
            if isinstance(row.asset_key, str) and row.asset_key.strip()
        }

        for row in pending_rows:
            asset_key = str(row.asset_key or "").strip()
            if not asset_key:
                continue
            # Conflict rows carry a per-file token; an ignored title clears them too.
            if strip_idarr_conflict_token(asset_key) in ignored_asset_keys:
                self.db.delete(row)
                removed_pending += 1
                current_pending_keys.discard(asset_key)

        cache_rows = self._cache_query().all()
        for row in cache_rows:
            asset_key = str(row.asset_key or "").strip()
            if not asset_key:
                continue

            payload: dict[str, Any] = {}
            if isinstance(row.payload_json, str) and row.payload_json.strip():
                try:
                    parsed = json.loads(row.payload_json)
                    if isinstance(parsed, dict):
                        payload = parsed
                except Exception:
                    payload = {}

            status = str(payload.get("status") or "").strip().lower()
            payload_changed = False

            if strip_idarr_conflict_token(asset_key) in ignored_asset_keys:
                if status != "ignored":
                    payload["status"] = "ignored"
                    payload_changed = True
                    marked_ignored += 1
            elif status == "ignored":
                payload["status"] = "not_found"
                payload_changed = True
                unignored_reactivated += 1

                resolved = bool(
                    row.matched
                    or isinstance(row.tmdb_id, int)
                    or isinstance(row.tvdb_id, int)
                    or (isinstance(row.imdb_id, str) and row.imdb_id.strip())
                )
                if not resolved and asset_key not in current_pending_keys:
                    upsert_idarr_pending_match(
                        self.db,
                        asset_key=asset_key,
                        title=str(row.title or "").strip(),
                        year=row.year if isinstance(row.year, int) else None,
                        asset_type=str(row.asset_type or "").strip().lower(),
                    )
                    current_pending_keys.add(asset_key)
                    restored_pending += 1

            if payload_changed:
                row.payload_json = json.dumps(payload)

        self.db.commit()
        return {
            "removed_pending": removed_pending,
            "marked_ignored": marked_ignored,
            "restored_pending": restored_pending,
            "unignored_reactivated": unignored_reactivated,
        }

    def load_ignore_and_sync_pending(self) -> tuple[set[str], dict[str, int]]:
        ignored_asset_keys = self._load_ignored_asset_keys()
        sync_stats = self._sync_ignore_and_pending(ignored_asset_keys)
        return ignored_asset_keys, sync_stats

    def _prune_orphaned_cache_entries(self, source_dir: Path) -> dict[str, int]:
        log_info(LogTags.IDARR, "\U0001f9f9 Starting prune operation for orphaned cache entries...")
        try:
            # Recursive: asset drives keep files in subfolders (logos/, backgrounds/, ...);
            # a top-level listing would see none of them and prune the whole scope.
            current_files = {
                entry.name
                for entry in iter_file_entries(source_dir)
                if not entry.name.startswith(".")
            }
        except Exception as exc:
            log_warning(LogTags.IDARR, f"Failed to list source directory for orphan prune: {exc}")
            return {"removed_cache": 0, "removed_pending": 0}

        if not current_files:
            log_warning(
                LogTags.IDARR,
                f"Orphan prune skipped: no files found under {source_dir} (drive unmounted or empty?)",
            )
            return {"removed_cache": 0, "removed_pending": 0}

        cache_rows = self._load_all_cache_rows("orphan prune")
        if not cache_rows:
            return {"removed_cache": 0, "removed_pending": 0}

        orphan_rows: list[IdarrAssetCache] = []
        for row in cache_rows:
            payload: dict[str, Any] = {}
            if isinstance(row.payload_json, str) and row.payload_json.strip():
                try:
                    parsed = json.loads(row.payload_json)
                    if isinstance(parsed, dict):
                        payload = parsed
                except Exception:
                    payload = {}

            original_filenames = payload.get("original_filenames") if isinstance(payload.get("original_filenames"), list) else []
            current_filenames = payload.get("current_filenames") if isinstance(payload.get("current_filenames"), list) else []

            relevant_filenames = {
                Path(str(name)).name
                for name in [*original_filenames, *current_filenames]
                if isinstance(name, str) and str(name).strip()
            }

            if relevant_filenames and relevant_filenames & current_files:
                continue
            orphan_rows.append(row)

        if not orphan_rows:
            return {"removed_cache": 0, "removed_pending": 0}

        # A partially-mounted drive looks like mass deletion; refuse rather than gut the
        # scope's cache and trigger a full re-enrichment storm on the next run.
        if len(cache_rows) >= 20 and len(orphan_rows) > 0.6 * len(cache_rows):
            log_warning(
                LogTags.IDARR,
                f"Orphan prune skipped: {len(orphan_rows)}/{len(cache_rows)} cache rows have no file on disk — "
                f"that looks like a missing/partial drive, not cleanup. Check {source_dir} or prune manually.",
            )
            return {"removed_cache": 0, "removed_pending": 0}

        removed_keys: list[str] = []
        removed_titles: list[str] = []
        for row in orphan_rows:
            if isinstance(row.asset_key, str) and row.asset_key.strip():
                removed_keys.append(str(row.asset_key))
            title = str(row.title or "").strip()
            if title:
                if isinstance(row.year, int):
                    removed_titles.append(f"{title} ({row.year})")
                else:
                    removed_titles.append(title)
            self.db.delete(row)

        removed_pending = 0
        if removed_keys:
            pending_rows = self._pending_query().filter(IdarrPendingMatch.asset_key.in_(removed_keys)).all()
            for pending_row in pending_rows:
                self.db.delete(pending_row)
                removed_pending += 1

        try:
            self.db.commit()
        except Exception as exc:
            self.db.rollback()
            log_warning(LogTags.IDARR, f"Failed to commit orphan prune changes: {exc}")
            return {"removed_cache": 0, "removed_pending": 0}

        for title in removed_titles[:25]:
            log_info(LogTags.IDARR, f"\U0001f5d1\ufe0f Removed orphaned cache entry: {title}")
        if len(removed_titles) > 25:
            log_info(LogTags.IDARR, f"Additional orphaned cache entries removed: {len(removed_titles) - 25}")

        log_info(
            LogTags.IDARR,
            f"Orphan prune complete: removed_cache={len(removed_keys)}, removed_pending={removed_pending}",
            removed_cache=len(removed_keys),
            removed_pending=removed_pending,
        )

        return {"removed_cache": len(removed_keys), "removed_pending": removed_pending}

    @staticmethod
    def _ensure_duplicates_dir() -> Path:
        duplicates_dir = app_settings.config_dir / "idarr" / "duplicates"
        duplicates_dir.mkdir(parents=True, exist_ok=True)
        return duplicates_dir

    @staticmethod
    def _strip_id_tags_from_filename(filename: str) -> str:
        path_obj = Path(filename)
        cleaned_stem = ID_TAG_BLOCK_REGEX.sub("", path_obj.stem)
        cleaned_stem = " ".join(cleaned_stem.split()).strip()
        if not cleaned_stem:
            return filename
        return f"{cleaned_stem}{path_obj.suffix}"

    @staticmethod
    def _asset_subtype_log_label(asset: dict[str, Any]) -> str:
        # " [logo]"/" [background]"/" [squareart]" for asset-drive files, else "" — disambiguates the
        # same title logged once per artwork type on asset drives.
        subtype = str(asset.get("asset_subtype") or "").strip().lower()
        if subtype == "card":
            episode = CARD_SUFFIX_REGEX.search(Path(str(asset.get("file_path") or "")).stem)
            return f" [card S{int(episode.group(1)):02d}E{int(episode.group(2)):02d}]" if episode else " [card]"
        return f" [{subtype}]" if subtype in ITEM_ARTWORK_TYPES else ""

    @staticmethod
    def _generate_new_filename(asset: dict[str, Any], old_filename: str) -> str:
        stripped_old_filename = IdarrRunner._strip_id_tags_from_filename(old_filename)
        old_stem = Path(stripped_old_filename).stem
        ext = Path(stripped_old_filename).suffix

        # Asset drive files always use a fixed extension and carry a subtype label
        asset_subtype = str(asset.get("asset_subtype") or "").strip().lower()
        if asset_subtype == "logo":
            ext = ".png"
            asset_subtype_label = " - logo"
        elif asset_subtype == "background":
            ext = ".jpg"
            asset_subtype_label = " - background"
        elif asset_subtype == "squareart":
            ext = ".jpg"
            asset_subtype_label = " - squareart"
        elif asset_subtype == "card":
            # A card keeps its episode as its label, written the one way the renamer reads.
            ext = ".jpg"
            episode = CARD_SUFFIX_REGEX.search(old_stem)
            asset_subtype_label = f" - S{int(episode.group(1)):02d}E{int(episode.group(2)):02d}" if episode else ""
        else:
            asset_subtype_label = ""

        base_title = str(asset.get("new_title") or asset.get("title") or old_stem).strip()
        base_year: int | None = None
        if isinstance(asset.get("new_year"), int):
            base_year = int(asset.get("new_year"))
        elif isinstance(asset.get("year"), int):
            base_year = int(asset.get("year"))

        id_parts: list[str] = []

        tmdb_id: int | None = None
        if isinstance(asset.get("new_tmdb_id"), int):
            tmdb_id = int(asset.get("new_tmdb_id"))
        elif isinstance(asset.get("tmdb_id"), int):
            tmdb_id = int(asset.get("tmdb_id"))

        tvdb_id: int | None = None
        if isinstance(asset.get("new_tvdb_id"), int):
            tvdb_id = int(asset.get("new_tvdb_id"))
        elif isinstance(asset.get("tvdb_id"), int):
            tvdb_id = int(asset.get("tvdb_id"))

        imdb_id: str | None = None
        if isinstance(asset.get("new_imdb_id"), str):
            imdb_id = str(asset.get("new_imdb_id"))
        elif isinstance(asset.get("imdb_id"), str):
            imdb_id = str(asset.get("imdb_id"))

        if tmdb_id:
            id_parts.append(f"tmdb-{tmdb_id}")
        if tvdb_id and str(asset.get("type") or "").strip().lower() == "show":
            id_parts.append(f"tvdb-{tvdb_id}")
        if imdb_id and imdb_id.startswith("tt"):
            id_parts.append(f"imdb-{imdb_id}")
        suffix = "".join(f" {{{part}}}" for part in id_parts)

        season_suffix = ""
        season_match = SEASON_SUFFIX_REGEX.search(stripped_old_filename)
        if season_match:
            season_suffix = season_match.group(0)

        normalized_base_title = " ".join(base_title.split()).strip()
        asset_type = str(asset.get("type") or "").strip().lower()
        if asset_type == "collection" and base_year:
            collection_match = re.match(r"^(.*?)\s+Collection$", normalized_base_title, re.IGNORECASE)
            if collection_match:
                collection_name = str(collection_match.group(1) or "").strip()
                existing_year_match = re.search(r"\((\d{4})\)\s*$", collection_name)
                if existing_year_match and int(existing_year_match.group(1)) == int(base_year):
                    base = f"{collection_name} Collection"
                else:
                    base = f"{collection_name} ({base_year}) Collection"
            else:
                base = f"{normalized_base_title} ({base_year})"
        else:
            base = f"{normalized_base_title}{f' ({base_year})' if base_year else ''}"

        new_name = f"{base}{suffix}{season_suffix}{asset_subtype_label}{ext}"

        cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1F]', "", new_name)
        cleaned = " ".join(cleaned.split()).strip()
        return cleaned or old_filename

    def generate_new_filename(self, asset: dict[str, Any], old_filename: str) -> str:
        return self._generate_new_filename(asset, old_filename)

    def _sync_asset_ids_from_cache(self, assets: list[dict[str, Any]]) -> int:
        # A file whose tags agreed with the cache at scan time keeps stale ids when a later
        # file's fetch corrects the item mid-run; realign so every file renames against the
        # item's final ids and collisions surface as conflicts instead of no-oping.
        wanted: dict[tuple[str, int], list[dict[str, Any]]] = {}
        for asset in assets:
            asset_type = str(asset.get("type") or "").strip().lower()
            if asset_type in LIBRARY_TYPES and isinstance(asset.get("tmdb_id"), int):
                wanted.setdefault((asset_type, int(asset["tmdb_id"])), []).append(asset)
        if not wanted:
            return 0
        rows = (
            self._cache_query()
            .filter(IdarrAssetCache.matched == True)  # noqa: E712
            .filter(IdarrAssetCache.tmdb_id.in_({tmdb for _, tmdb in wanted}))
            .all()
        )
        realigned = 0
        for row in rows:
            row_type = str(getattr(row, "asset_type", "") or "").strip().lower()
            row_tmdb = getattr(row, "tmdb_id", None)
            if not isinstance(row_tmdb, int) or (row_type, row_tmdb) not in wanted:
                continue
            cache_imdb = str(getattr(row, "imdb_id", "") or "").strip() or None
            cache_tvdb = getattr(row, "tvdb_id", None)
            for asset in wanted[(row_type, row_tmdb)]:
                changes: list[str] = []
                asset_imdb = str(asset.get("imdb_id") or "").strip() or None
                if cache_imdb and asset_imdb != cache_imdb:
                    changes.append(f"imdb {asset_imdb or 'none'} → {cache_imdb}")
                    asset["imdb_id"] = cache_imdb
                if row_type == "show" and isinstance(cache_tvdb, int) and asset.get("tvdb_id") != cache_tvdb:
                    changes.append(f"tvdb {asset.get('tvdb_id') or 'none'} → {cache_tvdb}")
                    asset["tvdb_id"] = cache_tvdb
                if changes:
                    realigned += 1
                    if bool(app_settings.debug):
                        _file_label = Path(asset["file_path"]).name if asset.get("file_path") else str(asset.get("title") or "?")
                        log_debug(
                            LogTags.IDARR,
                            f"Realigned {_file_label} to final cache IDs ({', '.join(changes)})",
                        )
        return realigned

    def is_ignored(self, asset: dict[str, Any], ignored_asset_keys: set[str]) -> bool:
        asset_type = str(asset.get("type") or "")
        title = str(asset.get("title") or "")
        year = asset.get("year") if isinstance(asset.get("year"), int) else None
        candidate_keys = {self._asset_key(asset_type=asset_type, title=title, year=year)}
        # Ignore entries copied from matched cache rows are ID-keyed (type::tmdb=…),
        # so the title-keyed form alone can never see them.
        tmdb_id = asset.get("tmdb_id") if isinstance(asset.get("tmdb_id"), int) else None
        tvdb_id = asset.get("tvdb_id") if isinstance(asset.get("tvdb_id"), int) else None
        imdb_id = str(asset.get("imdb_id") or "").strip() or None
        if tmdb_id is not None:
            candidate_keys.add(self._asset_key(asset_type=asset_type, title=title, year=year, tmdb_id=tmdb_id))
        if tvdb_id is not None:
            candidate_keys.add(self._asset_key(asset_type=asset_type, title=title, year=year, tvdb_id=tvdb_id))
        if imdb_id:
            candidate_keys.add(self._asset_key(asset_type=asset_type, title=title, year=year, imdb_id=imdb_id))
        return not candidate_keys.isdisjoint(ignored_asset_keys)

    @staticmethod
    def _archive_duplicate(file_path: Path, duplicates_dir: Path, dry_run: bool) -> tuple[bool, str | None]:
        archived_name = file_path.name
        archived_path = duplicates_dir / archived_name
        if archived_path.exists():
            archived_name = f"{file_path.stem}_{int(time.time())}{file_path.suffix}"
            archived_path = duplicates_dir / archived_name
        if dry_run:
            return True, str(archived_path)
        try:
            shutil.move(str(file_path), str(archived_path))
            return True, str(archived_path)
        except Exception:
            return False, None

    def _update_cache_rename_history(self, *, asset: dict[str, Any], old_filename: str, new_filename: str) -> bool:
        if old_filename == new_filename:
            return False

        asset_type = str(asset.get("type") or "").strip().lower()
        title = str(asset.get("title") or "").strip()
        year = asset.get("year") if isinstance(asset.get("year"), int) else None
        if not asset_type or not title:
            return False

        asset_key = self._asset_key(asset_type=asset_type, title=title, year=year)
        # Rows for resolved items are stored under the ID-keyed form; try that first.
        _rh_tmdb = int(asset["tmdb_id"]) if isinstance(asset.get("tmdb_id"), int) else None
        _rh_tvdb = int(asset["tvdb_id"]) if isinstance(asset.get("tvdb_id"), int) else None
        _rh_imdb = str(asset.get("imdb_id") or "").strip() or None
        if self._has_matching_id(asset):
            id_keyed = self._asset_key(asset_type=asset_type, title=title, year=year,
                                       tmdb_id=_rh_tmdb, tvdb_id=_rh_tvdb, imdb_id=_rh_imdb)
            row = self._cache_query().filter(IdarrAssetCache.asset_key == id_keyed).first()
            if not row and id_keyed != asset_key:
                row = self._cache_query().filter(IdarrAssetCache.asset_key == asset_key).first()
        else:
            row = self._cache_query().filter(IdarrAssetCache.asset_key == asset_key).first()
            if not row:
                # Unmatched rows live under the ``pending::`` key now; record history there.
                pending_key = self._asset_key(asset_type="pending", title=title, year=year)
                if pending_key != asset_key:
                    row = self._cache_query().filter(IdarrAssetCache.asset_key == pending_key).first()
        if not row:
            return False

        payload: dict[str, Any] = {}
        if isinstance(row.payload_json, str) and row.payload_json.strip():
            try:
                parsed = json.loads(row.payload_json)
                if isinstance(parsed, dict):
                    payload = parsed
            except Exception:
                payload = {}

        rename_history = self._compact_rename_history(payload.get("rename_history"))
        rename_history.append(
            {
                "from": old_filename,
                "to": new_filename,
                "timestamp": datetime.now(timezone.utc).isoformat(),
            }
        )
        payload["rename_history"] = self._compact_rename_history(rename_history)

        original_filenames = payload.get("original_filenames")
        if not isinstance(original_filenames, list):
            original_filenames = []
        original_set = {str(value) for value in original_filenames if isinstance(value, str)}
        original_set.add(old_filename)
        payload["original_filenames"] = sorted(original_set)

        current_filenames = payload.get("current_filenames")
        if not isinstance(current_filenames, list):
            current_filenames = []
        current_set = {str(value) for value in current_filenames if isinstance(value, str)}
        if old_filename in current_set:
            current_set.remove(old_filename)
        current_set.add(new_filename)
        payload["current_filenames"] = sorted(current_set)

        row.payload_json = json.dumps(payload)
        return True

    @staticmethod
    def _write_duplicate_log_csv(
        rows: list[dict[str, Any]],
        duplicates_dir: Path,
        dry_run: bool,
    ) -> str | None:
        if not rows:
            return None
        csv_path = duplicates_dir / "duplicate_conflicts.csv"
        if dry_run:
            return str(csv_path)

        fieldnames = [
            "timestamp",
            "source_path",
            "target_path",
            "resolution",
            "archived_path",
            "action_mode",
            "dry_run",
        ]
        with csv_path.open("w", newline="", encoding="utf-8") as file_obj:
            writer = csv.DictWriter(file_obj, fieldnames=fieldnames, extrasaction='ignore')
            writer.writeheader()
            for row in rows:
                writer.writerow(row)
        return str(csv_path)

    @staticmethod
    def _rename_in_place(source: Path, target_name: str, dry_run: bool) -> bool:
        destination = source.with_name(target_name)
        if destination == source:
            return True
        if destination.exists():
            return False
        if dry_run:
            return True
        source.rename(destination)
        return True

    @staticmethod
    def _convert_asset_drive_file(file_path: Path, asset_subtype: str) -> None:
        """Re-encode an asset drive file to its required format.

        Logos are always PNG with alpha preserved; backgrounds and square art are
        always JPEG flattened to RGB. Called after rename when the original
        extension differed from the target.
        """
        try:
            img = Image.open(file_path)
            if asset_subtype == "logo":
                if img.mode != "RGBA":
                    img = img.convert("RGBA")
                img.save(file_path, "PNG")
            elif asset_subtype in ("background", "squareart", "card"):
                if img.mode in ("RGBA", "LA", "P"):
                    background = Image.new("RGB", img.size, (0, 0, 0))
                    converted = img.convert("RGBA") if img.mode == "P" else img
                    background.paste(converted, mask=converted.split()[-1])
                    img = background
                elif img.mode != "RGB":
                    img = img.convert("RGB")
                img.save(file_path, "JPEG", quality=95, subsampling=0)
        except (UnidentifiedImageError, Exception) as exc:
            log_warning(LogTags.IDARR, f"Asset format conversion failed for '{file_path.name}': {exc}")


    @staticmethod
    def _is_filename_too_long(filename: str, limit: int = 255) -> bool:
        return len(filename) > limit

    def _log_operation_rows(self, operation_rows: list[dict[str, Any]], *, debug_enabled: bool) -> None:
        total_operations = len(operation_rows)
        if total_operations == 0:
            log_info(LogTags.IDARR, "No file updates were needed")
            return

        success_count = sum(1 for row in operation_rows if str(row.get("status") or "").lower() == "success")
        skipped_count = sum(1 for row in operation_rows if str(row.get("status") or "").lower() == "skipped")
        failed_count = total_operations - success_count - skipped_count

        log_info(
            LogTags.IDARR,
            f"File rename summary: total={total_operations}, success={success_count}, skipped={skipped_count}, failed={failed_count}",
            total_operations=total_operations,
            success_count=success_count,
            skipped_count=skipped_count,
            failed_count=failed_count,
        )

        rows_to_log = operation_rows if debug_enabled else operation_rows[:25]
        for index, row in enumerate(rows_to_log, start=1):
            operation = str(row.get("operation") or "unknown").lower()
            status = str(row.get("status") or "unknown").lower()
            reason = str(row.get("reason") or "")
            from_path = str(row.get("from_path") or "")
            to_path = str(row.get("to_path") or "")
            from_name = Path(from_path).name if from_path else ""
            to_name = Path(to_path).name if to_path else ""

            log_info(
                LogTags.IDARR,
                f"{index}/{len(rows_to_log)} {operation.upper()}: {from_name} -> {to_name} [{status}] {reason}",
                operation=operation,
                status=status,
                reason=reason,
                from_path=from_path,
                to_path=to_path,
            )

        if not debug_enabled and total_operations > len(rows_to_log):
            omitted = total_operations - len(rows_to_log)
            log_info(
                LogTags.IDARR,
                f"Additional file actions omitted: {omitted} (enable PosterFlow debug for full per-file output)",
                omitted_operations=omitted,
            )

    def rename_files(
        self,
        *,
        assets: list[dict[str, Any]],
        dry_run: bool,
        progress_callback: Callable[[int, int, str], None] | None = None,
    ) -> dict[str, Any]:
        renamed_count = 0
        skipped_count = 0
        duplicate_conflicts = 0
        cache_history_updated = False
        conflict_rows: list[dict[str, Any]] = []
        operation_rows: list[dict[str, Any]] = []
        duplicates_dir_for_log: Path | None = None
        total_assets = len(assets)
        progress_interval = 25

        _target_to_indices: dict[str, list[int]] = {}
        _precomputed_filenames: list[str] = []
        for _pi, _pa in enumerate(assets):
            _sf = _pa["file_path"]
            _nf = self.generate_new_filename(_pa, _sf.name)
            _precomputed_filenames.append(_nf)
            _key = str(_sf.parent / _nf)
            _target_to_indices.setdefault(_key, []).append(_pi)

        _intra_conflict_indices: set[int] = set()
        for _norm_target, _idxs in _target_to_indices.items():
            if len(_idxs) < 2:
                continue
            _src_paths = [str(assets[_i]["file_path"]) for _i in _idxs]
            conflict_rows.append(
                {
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                    "source_path": _src_paths[0],
                    "source_paths": _src_paths,
                    "target_path": _norm_target,
                    "resolution": "intra_batch_filename_conflict",
                    "archived_path": "",
                    "action_mode": "rename",
                    "dry_run": str(dry_run).lower(),
                }
            )
            _c_first = assets[_idxs[0]]
            _c_title = str(_c_first.get("title") or "?")
            _c_year = f" ({_c_first['year']})" if isinstance(_c_first.get("year"), int) else ""
            _c_tmdb = f" [tmdb-{_c_first['tmdb_id']}]" if isinstance(_c_first.get("tmdb_id"), int) else ""
            _c_files = ", ".join(Path(p).name for p in _src_paths)
            log_warning(
                LogTags.IDARR,
                f"Same item, different IDs — {_c_title}{_c_year}{_c_tmdb}: {len(_idxs)} files map to one "
                f"corrected name “{Path(_norm_target).name}”, skipped for you to pick which to keep. Files: {_c_files}",
            )
            for _i in _idxs:
                _intra_conflict_indices.add(_i)
                duplicate_conflicts += 1
                skipped_count += 1
                operation_rows.append(
                    {
                        "operation": "rename",
                        "from_path": str(assets[_i]["file_path"]),
                        "to_path": _norm_target,
                        "status": "skipped",
                        "revert_supported": False,
                        "reason": "intra_batch_filename_conflict",
                    }
                )

        for index, asset in enumerate(assets, start=1):
            if (index - 1) in _intra_conflict_indices:
                continue
            source_file = asset["file_path"]
            new_filename = self.generate_new_filename(asset, source_file.name)
            original_path = str(source_file)
            new_path = str(source_file.with_name(new_filename))
            if bool(asset.get("review_required", False)):
                skipped_count += 1
                operation_rows.append(
                    {
                        "operation": "rename",
                        "from_path": original_path,
                        "to_path": new_path,
                        "status": "skipped",
                        "revert_supported": False,
                        "reason": "review_required_low_confidence_alternate",
                    }
                )
                continue
            if self._is_filename_too_long(new_filename):
                skipped_count += 1
                operation_rows.append(
                    {
                        "operation": "rename",
                        "from_path": original_path,
                        "to_path": new_path,
                        "status": "skipped",
                        "revert_supported": False,
                        "reason": "filename_too_long",
                    }
                )
                continue
            renamed = self._rename_in_place(source_file, new_filename, dry_run)
            if renamed:
                if source_file.name != new_filename:
                    renamed_count += 1
                    if not dry_run:
                        cache_history_updated = self._update_cache_rename_history(
                            asset=asset,
                            old_filename=source_file.name,
                            new_filename=new_filename,
                        ) or cache_history_updated
                        # Convert asset drive files when extension changed (e.g. webp → png/jpg)
                        _asset_subtype = str(asset.get("asset_subtype") or "").strip().lower()
                        if _asset_subtype and source_file.suffix.lower() != Path(new_filename).suffix.lower():
                            self._convert_asset_drive_file(source_file.with_name(new_filename), _asset_subtype)

                        asset["file_path"] = source_file.with_name(new_filename)
                    operation_rows.append(
                        {
                            "operation": "rename",
                            "from_path": original_path,
                            "to_path": new_path,
                            "status": "success",
                            "revert_supported": True,
                            "reason": "in_place_rename",
                        }
                    )
            else:
                # Destination already exists — compare mtimes to decide which is newer
                destination = source_file.with_name(new_filename)
                dupe_dir = self._ensure_duplicates_dir()
                if duplicates_dir_for_log is None:
                    duplicates_dir_for_log = dupe_dir

                try:
                    source_mtime = source_file.stat().st_mtime
                    destination_mtime = destination.stat().st_mtime
                except OSError:
                    source_mtime = 0.0
                    destination_mtime = 0.0

                duplicate_conflicts += 1

                # Bulk run + newer incoming → silently replace. Manual resolve, or older/same-age
                # incoming → surface a picker and move nothing.
                if source_mtime > destination_mtime and not bool(asset.get("_resolved_manually")):
                    archived, archived_path = self._archive_duplicate(destination, dupe_dir, dry_run)
                    if archived:
                        ok = self._rename_in_place(source_file, new_filename, dry_run)
                        if ok:
                            if source_file.name != new_filename:
                                renamed_count += 1
                                if not dry_run:
                                    cache_history_updated = self._update_cache_rename_history(
                                        asset=asset,
                                        old_filename=source_file.name,
                                        new_filename=new_filename,
                                    ) or cache_history_updated
                                    asset["file_path"] = source_file.with_name(new_filename)
                            conflict_rows.append(
                                {
                                    "timestamp": datetime.now(timezone.utc).isoformat(),
                                    "source_path": str(source_file),
                                    "target_path": new_path,
                                    "resolution": "archived_older_existing_renamed_newer_incoming",
                                    "archived_path": archived_path or "",
                                    "action_mode": "rename",
                                    "dry_run": str(dry_run).lower(),
                                }
                            )
                            operation_rows.append(
                                {
                                    "operation": "rename",
                                    "from_path": original_path,
                                    "to_path": new_path,
                                    "status": "success",
                                    "revert_supported": True,
                                    "reason": "archived_older_existing_renamed_newer_incoming",
                                }
                            )
                        else:
                            skipped_count += 1
                            operation_rows.append(
                                {
                                    "operation": "rename",
                                    "from_path": original_path,
                                    "to_path": new_path,
                                    "status": "skipped",
                                    "revert_supported": False,
                                    "reason": "in_place_conflict_rename_failed_after_archive",
                                }
                            )
                    else:
                        # Archive failed → leave both in place, resolve via picker.
                        skipped_count += 1
                        conflict_rows.append(
                            {
                                "timestamp": datetime.now(timezone.utc).isoformat(),
                                "source_path": str(source_file),
                                "target_path": new_path,
                                "resolution": "rename_target_exists",
                                "archived_path": "",
                                "action_mode": "rename",
                                "dry_run": str(dry_run).lower(),
                            }
                        )
                        operation_rows.append(
                            {
                                "operation": "rename",
                                "from_path": original_path,
                                "to_path": new_path,
                                "status": "skipped",
                                "revert_supported": False,
                                "reason": "rename_target_exists",
                            }
                        )
                else:
                    # Manual resolve, or older/same-age incoming → surface a picker, move nothing.
                    skipped_count += 1
                    conflict_rows.append(
                        {
                            "timestamp": datetime.now(timezone.utc).isoformat(),
                            "source_path": str(source_file),
                            "target_path": new_path,
                            "resolution": "rename_target_exists",
                            "archived_path": "",
                            "action_mode": "rename",
                            "dry_run": str(dry_run).lower(),
                        }
                    )
                    operation_rows.append(
                        {
                            "operation": "rename",
                            "from_path": original_path,
                            "to_path": new_path,
                            "status": "skipped",
                            "revert_supported": False,
                            "reason": "rename_target_exists",
                        }
                    )

            if progress_callback and total_assets > 0 and (index == 1 or index % progress_interval == 0 or index == total_assets):
                try:
                    progress_callback(
                        index,
                        total_assets,
                        f"Renaming {index}/{total_assets} assets",
                    )
                except Exception:  # nosec B110
                    pass

        return {
            "renamed_count": renamed_count,
            "skipped_count": skipped_count,
            "duplicate_conflicts": duplicate_conflicts,
            "cache_history_updated": cache_history_updated,
            "conflict_rows": conflict_rows,
            "operation_rows": operation_rows,
            "duplicates_dir_for_log": duplicates_dir_for_log,
        }

    @staticmethod
    def _build_targeted_outcomes(
        *,
        assets: list[dict[str, Any]],
        operation_rows: list[dict[str, Any]],
        unmatched_assets: list[dict[str, Any]],
        source_dir: Path,
        selected_filenames: set[str],
        scope_token: str | None = None,
        ignored_assets: list[dict[str, Any]] | None = None,
    ) -> list[dict[str, Any]]:
        """Per-file result of a targeted (quick add) run.

        The caller uploads the `ready` and `ignored` rows and reports the rest back to the
        maker — a pending or conflicted file stays local until it is resolved.
        """
        renamed_from: dict[str, str] = {}
        skipped_reason: dict[str, str] = {}
        for row in operation_rows:
            status = str(row.get("status") or "").strip().lower()
            from_name = Path(str(row.get("from_path") or "")).name
            to_name = Path(str(row.get("to_path") or "")).name
            if status == "success" and from_name and to_name:
                renamed_from[to_name] = from_name
            elif status == "skipped" and from_name:
                skipped_reason[from_name] = str(row.get("reason") or "").strip() or "skipped"

        pending_names = {
            Path(str(item.get("source_path") or "")).name
            for item in unmatched_assets
            if str(item.get("source_path") or "").strip()
        }

        outcomes: list[dict[str, Any]] = []
        for asset in assets:
            file_path = asset.get("file_path")
            if not isinstance(file_path, Path):
                continue
            final_name = file_path.name
            source_name = renamed_from.get(final_name, final_name)
            try:
                relative_path = str(file_path.relative_to(source_dir))
            except ValueError:
                relative_path = final_name

            if not bool(asset.get("has_id", False)) or final_name in pending_names or source_name in pending_names:
                status = "pending"
                reason = (
                    str(asset.get("pending_reason") or "").strip()
                    or str(asset.get("match_reason") or "").strip()
                    or "no_match"
                )
            elif source_name in skipped_reason:
                status = "conflict"
                reason = skipped_reason[source_name]
            else:
                status = "ready"
                reason = ""

            title = str(asset.get("title") or "").strip()
            year = asset.get("year") if isinstance(asset.get("year"), int) else None
            # Same key _store_pending_assets gives the row, so the popup can act on it directly.
            asset_key = build_idarr_asset_key("pending", title, year, scope_token) if status == "pending" else ""
            outcomes.append(
                {
                    "source_filename": source_name,
                    "final_filename": final_name,
                    "relative_path": relative_path,
                    "title": title,
                    "year": year,
                    "asset_key": asset_key,
                    "status": status,
                    "reason": reason,
                    "uploaded": False,
                }
            )

        # A re-dropped file for an ignored title: reported as ignored and uploaded unchanged.
        for asset in ignored_assets or []:
            file_path = asset.get("file_path")
            if not isinstance(file_path, Path):
                continue
            try:
                relative_path = str(file_path.relative_to(source_dir))
            except ValueError:
                relative_path = file_path.name
            outcomes.append(
                {
                    "source_filename": file_path.name,
                    "final_filename": file_path.name,
                    "relative_path": relative_path,
                    "title": str(asset.get("title") or "").strip(),
                    "year": asset.get("year") if isinstance(asset.get("year"), int) else None,
                    "asset_key": "",
                    "status": "ignored",
                    "reason": "ignored_title",
                    "uploaded": False,
                }
            )

        # A selected file with no asset row never made it through the scan (unsupported name,
        # deleted mid-run); surface it rather than letting it vanish silently.
        seen = {str(row["source_filename"]).lower() for row in outcomes}
        seen.update(str(row["final_filename"]).lower() for row in outcomes)
        for filename in sorted(selected_filenames - seen):
            outcomes.append(
                {
                    "source_filename": filename,
                    "final_filename": filename,
                    "relative_path": filename,
                    "title": "",
                    "year": None,
                    "asset_key": "",
                    "status": "missing",
                    "reason": "not_scanned",
                    "uploaded": False,
                }
            )
        return outcomes

    def summarize_run(
        self,
        *,
        run_started_at: datetime,
        assets: list[dict[str, Any]],
        total_assets: int,
        unmatched_assets: list[dict[str, Any]],
        enrichment_stats: dict[str, Any],
        enrichment_details: list[dict[str, Any]],
        renamed_count: int,
        skipped_count: int,
        duplicate_conflicts: int,
        conflict_rows: list[dict[str, Any]],
        operation_rows: list[dict[str, Any]],
        duplicate_log_csv: str | None,
        ignored_count: int,
        ignore_pending_sync_stats: dict[str, int],
        pending_only: bool,
        orphan_prune_stats: dict[str, int],
        inactive_cache_prune_stats: dict[str, int],
        collisions_healed: int = 0,
    ) -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, Any]]:
        run_finished_at = datetime.now(timezone.utc)
        elapsed_seconds = max(0, int((run_finished_at - run_started_at).total_seconds()))
        elapsed = self._format_elapsed(elapsed_seconds)

        ambiguous_matches = sum(1 for item in unmatched_assets if str(item.get("match_reason") or "") == "ambiguous")
        tvdb_missing_tv = sum(
            1
            for asset in assets
            if str(asset.get("type") or "") == "show"
            and isinstance(asset.get("tmdb_id"), int)
            and not isinstance(asset.get("tvdb_id"), int)
        )
        reclassified_tv = int(enrichment_stats.get("reclassified_tv", 0))
        files_renamed = renamed_count
        summary_report = [
            {"label": "⏱️ Elapsed Time", "value": elapsed},
            {"label": "📦 Items Processed", "value": len(assets)},
            {"label": "✏️ Files Renamed", "value": files_renamed},
            {"label": "❌ Unmatched Items", "value": len(unmatched_assets)},
            {"label": "🤷 Ambiguous Matches", "value": ambiguous_matches},
            {"label": "📺 TVDB Missing (TV)", "value": tvdb_missing_tv},
            {"label": "🔁 Reclassified (TV)", "value": reclassified_tv},
            {"label": "💾 Cache Skipped", "value": int(enrichment_stats.get("freshness_skipped", 0))},
            {"label": "📡 TMDB API Calls", "value": int(enrichment_stats.get("tmdb_api_calls", 0))},
        ]
        # Only surface when it actually fired — a "0" line every run is noise.
        if collisions_healed:
            summary_report.append({"label": "🩹 Collisions Healed", "value": collisions_healed})

        stats = {
            "total_assets": total_assets,
            "processed_assets": len(assets),
            "elapsed_seconds": elapsed_seconds,
            "elapsed": elapsed,
            "renamed": renamed_count,
            "files_renamed": files_renamed,
            "skipped": skipped_count,
            "duplicate_conflicts": duplicate_conflicts,
            "duplicate_conflict_items": len(conflict_rows),
            "file_operations": len(operation_rows),
            "unmatched_assets": len(unmatched_assets),
            "ambiguous_matches": ambiguous_matches,
            "tvdb_missing_tv": tvdb_missing_tv,
            "reclassified_tv": reclassified_tv,
            "collisions_healed": collisions_healed,
            "ignored_assets": ignored_count,
            "ignore_pending_sync": ignore_pending_sync_stats,
            "pending_only": pending_only,
            "tmdb_enrichment": enrichment_stats,
            "orphan_prune": orphan_prune_stats,
            "inactive_cache_prune": inactive_cache_prune_stats,
        }

        details = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "elapsed_seconds": elapsed_seconds,
            "elapsed": elapsed,
            "enrichment": enrichment_stats,
            "enriched_items": enrichment_details[:50],
            "unmatched_items": unmatched_assets[:50],
            "duplicate_conflicts": conflict_rows[:100],
            "duplicate_log_csv": duplicate_log_csv,
            "file_operations": operation_rows,
            "ignore_pending_sync": ignore_pending_sync_stats,
            "orphan_prune": orphan_prune_stats,
            "inactive_cache_prune": inactive_cache_prune_stats,
            "summary_report": summary_report,
        }

        return summary_report, stats, details

    def run(
        self,
        config_data: dict[str, Any],
        progress_callback: Callable[[str, int, int, str], None] | None = None,
    ) -> IdarrRunnerResult:
        def _notify_progress(phase: str, progress: int, message: str) -> None:
            if not progress_callback:
                return
            try:
                normalized_progress = max(0, min(int(progress), 99))
                progress_callback(phase, normalized_progress, 100, message)
            except Exception as e:
                log_debug(LogTags.IDARR, f"IDarr progress callback failed: {e}")

        run_started_at = datetime.now(timezone.utc)
        self._ensure_idarr_tables_ready()
        source_dir = self._validate_source_dir(config_data)
        requested_scope_token = str(config_data.get("scope_token") or "").strip()
        if requested_scope_token:
            self._scope_token = requested_scope_token
        else:
            requested_index = config_data.get("sync_target_index")
            if isinstance(requested_index, int):
                self._scope_token = build_idarr_scope_token(requested_index, str(source_dir))
            else:
                self._scope_token = None
        dry_run = bool(config_data.get("dry_run", False))

        tmdb_api_key = str(config_data.get("tmdb_api_key", "")).strip()
        if not tmdb_api_key:
            raise ValueError("TMDB API key is required for IDarr runs")

        IdarrRunner._tmdb_note_success()  # fresh circuit breaker per run
        with IdarrRunner._tmdb_failure_lock:
            IdarrRunner._tmdb_last_failure_reason = ""

        warnings: list[str] = []

        compatibility_payload = {
            "limit": config_data.get("limit"),
            "frequency_days": config_data.get("frequency_days"),
            "tvdb_frequency": config_data.get("tvdb_frequency"),
            "recheck_limit": config_data.get("recheck_limit"),
            "debug": bool(app_settings.debug),
        }
        if compatibility_payload:
            log_info(
                LogTags.IDARR,
                (
                    "IDarr Settings: "
                    f"limit={compatibility_payload.get('limit')}, "
                    f"frequency_days={compatibility_payload.get('frequency_days')}, "
                    f"tvdb_frequency={compatibility_payload.get('tvdb_frequency')}, "
                    f"recheck_limit={compatibility_payload.get('recheck_limit')}, "
                    f"debug={compatibility_payload.get('debug')}"
                ),
            )
            log_debug(
                LogTags.IDARR,
                f"IDarr Settings payload: {json.dumps(compatibility_payload, default=str, sort_keys=True)}",
            )
            _notify_progress("initializing", 3, "Loaded IDarr runtime settings")

        pending_only = bool(config_data.get("pending_matches", False))
        allowed_asset_keys: set[str] | None = None
        ignored_asset_keys = self._load_ignored_asset_keys()
        ignore_pending_sync_stats = {
            "removed_pending": 0,
            "marked_ignored": 0,
            "restored_pending": 0,
            "unignored_reactivated": 0,
        }

        try:
            ignored_asset_keys, ignore_pending_sync_stats = self.load_ignore_and_sync_pending()
        except Exception as exc:
            self.db.rollback()
            warnings.append(f"Failed to synchronize ignored/pending state: {exc}")
            log_warning(LogTags.IDARR, f"Failed to synchronize ignored/pending state: {exc}")

        ignored_count = 0
        if pending_only:
            pending_keys = self._load_pending_asset_keys()
            if not pending_keys:
                return IdarrRunnerResult(
                    success=True,
                    message="Pending-matches mode enabled but no pending items were found",
                    stats={"total_assets": 0, "total_matched": 0, "unmatched_assets": 0},
                    warnings=warnings,
                    unmatched_assets=[],
                )
            allowed_asset_keys = pending_keys
            log_info(LogTags.IDARR, f"Pending-matches mode enabled: {len(pending_keys)} item(s) queued")

        selected_source_filenames = self._extract_selected_source_filenames(config_data)
        single_item_mode = bool(selected_source_filenames)
        if single_item_mode:
            _selected_sorted = sorted(selected_source_filenames)
            _selected_preview = ", ".join(_selected_sorted[:5])
            if len(_selected_sorted) > 5:
                _selected_preview += f" (and {len(_selected_sorted) - 5} more)"
            log_info(
                LogTags.IDARR,
                f"Targeted run: only processing {len(_selected_sorted)} selected file(s): {_selected_preview}",
                selected_count=len(_selected_sorted),
            )
            log_info(
                LogTags.IDARR,
                "Targeted run: skipping full-scope steps (non-image cleanup, unsupported-format check, cache pruning/maintenance)",
            )

        # Full-scope housekeeping (non-image cleanup, unsupported-format sweep) is skipped in
        # single-item mode — a targeted rename only needs the selected files.
        if bool(config_data.get("remove_non_image_files", False)) and not single_item_mode:
            removed_count, dry_run_count = self._remove_non_images(source_dir, dry_run=dry_run)
            log_info(
                LogTags.IDARR,
                f"Non-image cleanup complete: removed={removed_count}, dry_run_only={dry_run_count}",
                removed=removed_count,
                dry_run_only=dry_run_count,
            )
            _notify_progress("cleanup", 6, f"Cleanup complete: removed {removed_count} non-image file(s)")

        is_asset_drive = bool(config_data.get("is_asset_drive", False))
        is_psd_drive = bool(config_data.get("is_psd_drive", False))
        _scan_note = " (targeted: selected files only)" if single_item_mode else ""
        if is_asset_drive:
            log_info(
                LogTags.IDARR,
                f"Asset drive mode: scanning logos/, backgrounds/, squareart/ and cards/ subfolders of: {source_dir}{_scan_note}",
                source_dir=str(source_dir),
            )
            _notify_progress("scanning", 9, f"Scanning asset drive subfolders{_scan_note}: {source_dir}")
            assets = self.scan_asset_drive_subfolders(source_dir, only_filenames=selected_source_filenames or None)
        elif is_psd_drive:
            # PSD drive: a flat folder using asset-style matching (no season-suffix hints, since
            # PSD source files don't carry season info) but without the logos/backgrounds/squareart subfolders.
            log_info(
                LogTags.IDARR,
                f"PSD drive mode: scanning flat folder with asset-style matching: {source_dir}{_scan_note}",
                source_dir=str(source_dir),
            )
            _notify_progress("scanning", 9, f"Scanning PSD drive folder{_scan_note}: {source_dir}")
            assets = self._scan_assets_for_asset_drive(source_dir, only_filenames=selected_source_filenames or None)
        else:
            log_info(LogTags.IDARR, f"Scanning directory for image assets: {source_dir}{_scan_note}", source_dir=str(source_dir))
            _notify_progress("scanning", 9, f"Scanning source folder{_scan_note}: {source_dir}")
            assets = self.scan_files_in_flat_folder(source_dir, only_filenames=selected_source_filenames or None)

        if not single_item_mode:
            unsupported_files = self._find_unsupported_image_files(source_dir, is_asset_drive=is_asset_drive)
            if unsupported_files:
                ext_groups: dict[str, list[str]] = {}
                for _uf in unsupported_files:
                    ext_groups.setdefault(_uf.suffix.lower(), []).append(_uf.name)
                for _ext, _names in sorted(ext_groups.items()):
                    _examples = ", ".join(_names[:3])
                    if len(_names) > 3:
                        _examples += f" (and {len(_names) - 3} more)"
                    _msg = f"Unsupported file format {_ext}: {_examples} — these files cannot be renamed or processed"
                    warnings.append(_msg)
                    log_warning(LogTags.IDARR, _msg)

        if selected_source_filenames:
            assets = [
                asset
                for asset in assets
                if self._asset_matches_selected_file(asset, selected_source_filenames)
            ]

        total_assets = len(assets)
        if total_assets == 0:
            if selected_source_filenames:
                log_info(
                    LogTags.IDARR,
                    f"No uploaded source files matched for scoped IDarr run in: {source_dir}",
                    source_dir=str(source_dir),
                    selected_count=len(selected_source_filenames),
                )
                _notify_progress("scanning", 12, "No selected upload files were found in source folder")
            else:
                log_info(LogTags.IDARR, f"No image assets found in source folder: {source_dir}", source_dir=str(source_dir))
                _notify_progress("scanning", 12, "No image assets found in source folder")
        elif single_item_mode:
            log_info(
                LogTags.IDARR,
                f"Targeted scan complete: found {total_assets} of {len(selected_source_filenames)} selected file(s) — rest of folder not scanned",
                total_assets=total_assets,
            )
            _notify_progress("scanning", 12, f"Targeted scan found {total_assets} selected file(s)")
        else:
            log_info(LogTags.IDARR, f"Completed scanning: discovered {total_assets} image asset(s)", total_assets=total_assets)
            _notify_progress("scanning", 12, f"Discovered {total_assets} image asset(s)")

        # Excluded drops still get a targeted outcome, so the popup never calls them "not scanned".
        ignored_assets: list[dict[str, Any]] = []
        if ignored_asset_keys:
            kept_assets: list[dict[str, Any]] = []
            for asset in assets:
                if self.is_ignored(asset, ignored_asset_keys):
                    ignored_assets.append(asset)
                else:
                    kept_assets.append(asset)
            ignored_count = len(assets) - len(kept_assets)
            assets = kept_assets
            if ignored_count > 0:
                log_info(LogTags.IDARR, f"Ignored assets excluded: {ignored_count}", ignored_count=ignored_count)

        if bool(config_data.get("skip_collections", False)):
            before_count = len(assets)
            assets = [asset for asset in assets if asset.get("type") != "collection"]
            log_info(
                LogTags.IDARR,
                f"Collections skipped: {before_count - len(assets)}",
                skipped_collections=before_count - len(assets),
            )

        if pending_only and allowed_asset_keys is not None:
            assets = [
                asset
                for asset in assets
                if self._asset_key(
                    asset_type=str(asset.get("type") or ""),
                    title=str(asset.get("title") or ""),
                    year=asset.get("year") if isinstance(asset.get("year"), int) else None,
                ) in allowed_asset_keys
            ]

        assets = self.filter_items(assets, config_data)

        limit = config_data.get("limit")
        if isinstance(limit, int) and limit > 0:
            assets = assets[:limit]

        frequency_days = int(config_data.get("frequency_days", 30) or 30)
        tvdb_frequency = int(config_data.get("tvdb_frequency", 7) or 7)
        if frequency_days < 1:
            frequency_days = 1
        if tvdb_frequency < 1:
            tvdb_frequency = 1
        recheck_limit = config_data.get("recheck_limit")
        if not isinstance(recheck_limit, int) or recheck_limit < 1:
            recheck_limit = None  # no limit: every title past its days is rechecked in this run

        # Corrective pre-pass: clear freshness on rows poisoned by a past cross-type tmdb
        # collision so enrichment re-verifies and renames them back (e.g. a series mislabelled
        # with a movie's title). Self-limiting — only fires while the collision signature exists.
        collisions_healed = 0
        if not single_item_mode:
            try:
                collisions_healed = self._heal_cross_type_title_collisions()
                if collisions_healed:
                    self.db.flush()
                    log_info(LogTags.IDARR, f"Re-verifying {collisions_healed} cache row(s) with a cross-type title collision")
            except Exception as exc:
                self.db.rollback()
                log_warning(LogTags.IDARR, f"Cross-type collision heal skipped: {exc}")

        log_info(LogTags.IDARR, "Starting metadata enrichment via TMDB")
        _notify_progress("enrichment", 12, "Enriching metadata via TMDB")

        def _map_progress(current: int, total: int, start: int, end: int) -> int:
            if total <= 0:
                return start
            bounded_current = max(0, min(current, total))
            span = max(1, end - start)
            return start + int((bounded_current / total) * span)

        def _enrichment_progress(current: int, total: int, message: str) -> None:
            mapped_progress = _map_progress(current, total, 12, 78)
            _notify_progress("enrichment", mapped_progress, message)

        enrichment_stats, enrichment_details = self.handle_data(
            assets,
            tmdb_api_key,
            frequency_days=frequency_days,
            tvdb_frequency=tvdb_frequency,
            recheck_limit=recheck_limit,
            progress_callback=_enrichment_progress,
        )
        log_info(
            LogTags.IDARR,
            (
                "Completed metadata enrichment: "
                f"items={int(enrichment_stats.get('items_considered', 0))}, "
                f"tmdb={int(enrichment_stats.get('tmdb_assigned', 0))}, "
                f"tvdb={int(enrichment_stats.get('tvdb_assigned', 0))}, "
                f"imdb={int(enrichment_stats.get('imdb_assigned', 0))}, "
                f"api_calls={int(enrichment_stats.get('tmdb_api_calls', 0))}, "
                f"errors={int(enrichment_stats.get('errors', 0))}"
            ),
        )
        _notify_progress("enrichment", 78, "Metadata enrichment complete")
        tvdb_rehydrated = int(enrichment_stats.get("tvdb_rehydrate_calls", 0))
        if tvdb_rehydrated > 0:
            log_info(LogTags.IDARR, f"\u2705 Rehydrated {tvdb_rehydrated} TV series {'entry' if tvdb_rehydrated == 1 else 'entries'}.")
        log_info(LogTags.IDARR, f"\u2705 Completed metadata enrichment ({ignored_count} item(s) ignored by exclusion list)")
        inactive_cache_prune_stats = {"removed_cache": 0, "removed_pending": 0}
        try:
            self._store_asset_cache_rows(assets)
            active_keys: set[str] = set()
            for _aa in assets:
                if not (str(_aa.get("title") or "").strip() and str(_aa.get("type") or "").strip()):
                    continue
                _ak_type = str(_aa.get("type") or "")
                _ak_title = str(_aa.get("title") or "")
                _ak_year = _aa.get("year") if isinstance(_aa.get("year"), int) else None
                # Include provisional + pending:: keys so unmatched rows aren't pruned.
                active_keys.add(self._asset_key(asset_type=_ak_type, title=_ak_title, year=_ak_year))
                active_keys.add(self._asset_key(asset_type="pending", title=_ak_title, year=_ak_year))
                # Also include the ID-keyed form so resolved rows aren't pruned.
                _ak_tmdb = int(_aa["tmdb_id"]) if isinstance(_aa.get("tmdb_id"), int) else None
                _ak_tvdb = int(_aa["tvdb_id"]) if isinstance(_aa.get("tvdb_id"), int) else None
                _ak_imdb = str(_aa.get("imdb_id") or "").strip() or None
                if self._has_matching_id(_aa):
                    active_keys.add(self._asset_key(
                        asset_type=_ak_type, title=_ak_title, year=_ak_year,
                        tmdb_id=_ak_tmdb, tvdb_id=_ak_tvdb, imdb_id=_ak_imdb,
                    ))
            if not single_item_mode:
                inactive_cache_prune_stats = self._prune_inactive_cache_keys_for_source(source_dir, active_keys, in_subfolders=is_asset_drive)
                # Full scan = authoritative on-disk set; trim stale current_filenames.
                disk_filenames = {Path(str(a.get("file_path"))).name for a in assets if a.get("file_path")}
                trimmed_rows = self._trim_cache_filenames_to_disk(disk_filenames)
                if trimmed_rows:
                    log_info(LogTags.IDARR, f"Trimmed stale filenames from {trimmed_rows} cache row(s)")
                removed_dupe_ids = self._prune_duplicate_id_rows()
                if removed_dupe_ids:
                    log_info(LogTags.IDARR, f"Removed {removed_dupe_ids} duplicate id cache row(s)")
                removed_orphans = self._prune_orphaned_unmatched_rows()
                if removed_orphans:
                    log_info(LogTags.IDARR, f"Removed {removed_orphans} orphaned unmatched cache row(s)")
            self.db.commit()
        except Exception as exc:
            self.db.rollback()
            warnings.append(f"Failed to update IDarr cache table: {exc}")
            log_warning(LogTags.IDARR, f"Failed to update IDarr cache table: {exc}")

        realigned_ids = self._sync_asset_ids_from_cache(assets)
        if realigned_ids:
            log_info(LogTags.IDARR, f"Realigned {realigned_ids} file(s) to final cache IDs before rename")

        # Second pass: enrichment may have attached the ids/type an ID-keyed ignore
        # entry is stored under, so items missed at scan time are caught here.
        if ignored_asset_keys:
            kept_assets = []
            for asset in assets:
                if self.is_ignored(asset, ignored_asset_keys):
                    ignored_assets.append(asset)
                else:
                    kept_assets.append(asset)
            late_ignored = len(assets) - len(kept_assets)
            assets = kept_assets
            if late_ignored > 0:
                ignored_count += late_ignored
                log_info(LogTags.IDARR, f"Ignored assets excluded after enrichment: {late_ignored}", ignored_count=late_ignored)

        renamed_count = 0
        skipped_count = 0
        duplicate_conflicts = 0
        cache_history_updated = False
        conflict_rows: list[dict[str, Any]] = []
        operation_rows: list[dict[str, Any]] = []
        duplicates_dir_for_log: Path | None = None
        rename_mode = "DRY RUN" if dry_run else "LIVE"
        log_info(LogTags.IDARR, f"Starting file rename process ({rename_mode} mode)")
        _notify_progress("renaming", 80, f"Applying rename operations ({rename_mode.lower()} mode)")

        def _rename_progress(current: int, total: int, message: str) -> None:
            mapped_progress = _map_progress(current, total, 80, 95)
            _notify_progress("renaming", mapped_progress, message)

        rename_results = self.rename_files(
            assets=assets,
            dry_run=dry_run,
            progress_callback=_rename_progress,
        )
        renamed_count = int(rename_results.get("renamed_count") or 0)
        skipped_count = int(rename_results.get("skipped_count") or 0)
        duplicate_conflicts = int(rename_results.get("duplicate_conflicts") or 0)
        cache_history_updated = bool(rename_results.get("cache_history_updated"))
        conflict_rows = list(rename_results.get("conflict_rows") or [])
        operation_rows = list(rename_results.get("operation_rows") or [])
        duplicates_dir_for_log = rename_results.get("duplicates_dir_for_log") if isinstance(rename_results.get("duplicates_dir_for_log"), Path) else None
        _notify_progress(
            "renaming",
            95,
            f"Rename phase complete: renamed {renamed_count}, skipped {skipped_count}, conflicts {duplicate_conflicts}",
        )

        self._log_operation_rows(operation_rows, debug_enabled=bool(app_settings.debug))

        if cache_history_updated:
            try:
                self.db.commit()
            except Exception as exc:
                self.db.rollback()
                warnings.append(f"Failed to persist IDarr rename history: {exc}")
                log_warning(LogTags.IDARR, f"Failed to persist IDarr rename history: {exc}")

        unmatched_assets = [
            {
                "title": str(asset.get("title") or "").strip(),
                "year": asset.get("year") if isinstance(asset.get("year"), int) else None,
                "type": "pending",
                "match_reason": str(asset.get("match_reason") or "no_match").strip() or "no_match",
                "pending_reason": str(asset.get("pending_reason") or "").strip().lower() or None,
                "source_path": str(asset.get("file_path") or "").strip() or None,
            }
            for asset in assets
            if not bool(asset.get("has_id", False))
        ]
        if bool(app_settings.debug) and unmatched_assets:
            for _unmatched in unmatched_assets:
                _unmatched_title = str(_unmatched.get("title") or "unknown")
                _unmatched_subtype = self._asset_subtype_log_label(_unmatched)
                log_debug(LogTags.IDARR, f"❌ Unmatched: {_unmatched_title}{_unmatched_subtype}")

        duplicate_log_csv: str | None = None
        if conflict_rows:
            if duplicates_dir_for_log is None:
                duplicates_dir_for_log = self._ensure_duplicates_dir()
            try:
                duplicate_log_csv = self._write_duplicate_log_csv(conflict_rows, duplicates_dir_for_log, dry_run)
            except Exception as exc:
                warnings.append(f"Failed to write duplicate conflict CSV: {exc}")
                log_warning(LogTags.IDARR, f"Failed to write duplicate conflict CSV: {exc}")

        log_info(LogTags.IDARR, f"Unmatched assets found: {len(unmatched_assets)}", unmatched_count=len(unmatched_assets))
        conflict_pending_assets = self._collect_conflict_pending_assets(assets=assets, conflict_rows=conflict_rows)
        pending_assets_by_key: dict[str, dict[str, Any]] = {}
        for pending_asset in unmatched_assets:
            pending_key = self._pending_asset_key(
                asset_type=str(pending_asset.get("type") or ""),
                title=str(pending_asset.get("title") or ""),
                year=pending_asset.get("year") if isinstance(pending_asset.get("year"), int) else None,
                pending_reason=str(pending_asset.get("pending_reason") or pending_asset.get("match_reason") or ""),
                source_path=str(pending_asset.get("source_path") or ""),
            )
            pending_assets_by_key[pending_key] = pending_asset

        for pending_asset in conflict_pending_assets:
            pending_key = self._pending_asset_key(
                asset_type=str(pending_asset.get("type") or ""),
                title=str(pending_asset.get("title") or ""),
                year=pending_asset.get("year") if isinstance(pending_asset.get("year"), int) else None,
                pending_reason=str(pending_asset.get("pending_reason") or pending_asset.get("match_reason") or ""),
                source_path=str(pending_asset.get("source_path") or ""),
            )
            pending_assets_by_key[pending_key] = pending_asset

        scoped_asset_keys = {
            self._asset_key(
                asset_type=str(asset.get("type") or ""),
                title=str(asset.get("title") or ""),
                year=asset.get("year") if isinstance(asset.get("year"), int) else None,
            )
            for asset in assets
            if str(asset.get("title") or "").strip() and str(asset.get("type") or "").strip()
        }

        self._store_pending_assets(
            list(pending_assets_by_key.values()),
            scoped_asset_keys=scoped_asset_keys if single_item_mode else None,
        )
        try:
            ignored_asset_keys, ignore_pending_sync_stats = self.load_ignore_and_sync_pending()
        except Exception as exc:
            self.db.rollback()
            warnings.append(f"Failed to finalize ignored/pending sync: {exc}")
            log_warning(LogTags.IDARR, f"Failed to finalize ignored/pending sync: {exc}")

        if not single_item_mode:
            try:
                self._prune_orphaned_pending_cache_rows()
            except Exception as exc:
                self.db.rollback()
                warnings.append(f"Failed to prune orphaned pending cache rows: {exc}")
                log_warning(LogTags.IDARR, f"Failed to prune orphaned pending cache rows: {exc}")

        orphan_prune_stats = {"removed_cache": 0, "removed_pending": 0}
        # Default-on: matched rows for deleted files otherwise accumulate forever
        # (config "prune": false still disables it).
        if bool(config_data.get("prune", True)) and not single_item_mode:
            orphan_prune_stats = self._prune_orphaned_cache_entries(source_dir)

        _notify_progress("finalizing", 96, "Finalizing IDarr summary report")
        summary_report, stats, details = self.summarize_run(
            run_started_at=run_started_at,
            assets=assets,
            total_assets=total_assets,
            unmatched_assets=unmatched_assets,
            enrichment_stats=enrichment_stats,
            enrichment_details=enrichment_details,
            renamed_count=renamed_count,
            skipped_count=skipped_count,
            duplicate_conflicts=duplicate_conflicts,
            conflict_rows=conflict_rows,
            operation_rows=operation_rows,
            duplicate_log_csv=duplicate_log_csv,
            ignored_count=ignored_count,
            ignore_pending_sync_stats=ignore_pending_sync_stats,
            pending_only=pending_only,
            orphan_prune_stats=orphan_prune_stats,
            inactive_cache_prune_stats=inactive_cache_prune_stats,
            collisions_healed=collisions_healed,
        )
        if single_item_mode:
            details["targeted_outcomes"] = self._build_targeted_outcomes(
                assets=assets,
                operation_rows=operation_rows,
                unmatched_assets=unmatched_assets,
                source_dir=source_dir,
                selected_filenames=selected_source_filenames,
                scope_token=self._scope_token,
                ignored_assets=ignored_assets,
            )
        log_info(LogTags.IDARR, "Summary Report:")
        for _row in summary_report:
            log_info(LogTags.IDARR, f"{_row.get('label', '')}: {_row.get('value', '')}")

        tvdb_missing_assets = [
            a for a in assets
            if str(a.get("type") or "") == "show"
            and isinstance(a.get("tmdb_id"), int)
            and not isinstance(a.get("tvdb_id"), int)
        ]
        if tvdb_missing_assets:
            # Deduplicate by TMDB ID so base poster + season posters count as one show
            seen_tmdb: set[int] = set()
            tvdb_missing_unique: list[dict[str, Any]] = []
            for _a in tvdb_missing_assets:
                _tid = int(_a["tmdb_id"])
                if _tid not in seen_tmdb:
                    seen_tmdb.add(_tid)
                    tvdb_missing_unique.append(_a)
            log_info(LogTags.IDARR, f"📺 {len(tvdb_missing_unique)} TV show(s) still missing TVDB ID after enrichment:")
            for _a in sorted(tvdb_missing_unique, key=lambda x: str(x.get("title") or "").lower()):
                _title = str(_a.get("title") or "unknown")
                _year = f" ({_a['year']})" if isinstance(_a.get("year"), int) else ""
                _tmdb = f" [tmdb-{_a['tmdb_id']}]"
                log_info(LogTags.IDARR, f"  ○ {_title}{_year}{_tmdb}")

        _notify_progress("finalizing", 99, "IDarr run complete, saving final status")

        message = "IDarr tool run complete"
        return IdarrRunnerResult(
            success=True,
            message=message,
            stats=stats,
            warnings=warnings,
            unmatched_assets=unmatched_assets if bool(config_data.get("show_unmatched", False)) or pending_only else None,
            details=details,
        )
