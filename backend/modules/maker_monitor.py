"""The Maker Monitor job: which shows on the picked drives have a season premiering soon with no poster for it yet,
and which new titles TMDB lists as popular."""
import json
import os
import re
import threading
import traceback
import zlib
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterator, Literal

from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from core.app_timezone import today_in_app_tz
from core.job_queue import job_queue
from core.logging import LogIcons, LogTags, log_error, log_info, log_success, log_warning
from database import SessionLocal
from models.drive import Drive
from models.job import (
    JOB_STATUS_COMPLETED,
    JOB_STATUS_FAILED,
    JOB_STATUS_RUNNING,
    JOB_TYPE_MAKER_MONITOR,
    Job,
    create_job,
    format_complete_message,
    format_start_message,
    update_job_state,
)
from models.setting import get_setting, upsert_setting
from services import maker_tmdb
from services import tmdb
from services import tvdb
from services.notifications import send_notification, send_major_error_notification
from util.api_models import AnswerModel
from util.data.extract import TMDB_TAG_RE, TVDB_TAG_RE

SETTING_MAKER_MONITOR_CONFIG = "maker_tools_monitor_config"
SETTING_MAKER_MONITOR_LAST_RESULT = "maker_tools_monitor_last_result"
SETTING_MAKER_MONITOR_STATUS_CACHE = "maker_tools_monitor_status_cache"
SETTING_MAKER_MONITOR_QUIET = "maker_tools_monitor_quiet"  # premieres dismissed or held for a later reminder
MAKER_MONITOR_REMIND_DAYS = (7, 3, 1)  # the "remind later" choices: days before the premiere
MAKER_MONITOR_QUIET_KEEP_DAYS = 30  # how long a quieted premiere is remembered after its date once it leaves the results
MAKER_MONITOR_DEFAULT_MISSING_RETENTION_DAYS = 2
MAKER_MONITOR_TODAY_GRACE_DAYS = 1
MAKER_MONITOR_TVDB_SEASON_PROBES = 3  # newest seasons to check before giving up on undated placeholders
MAKER_MONITOR_WORKERS = 8  # matches the TVDB client's in-flight cap
MAKER_MONITOR_ENDED_RECHECK_DAYS = 30  # how long an ended show stays skipped before it's looked at again
SEASON_NUMBER_REGEX = re.compile(r"(?i)\s-\sseason\s*(\d+)")
SPECIALS_REGEX = re.compile(r"(?i)\s-\sspecials")


class MakerMonitorConfig(AnswerModel):
    tmdb_api_key: str = ""
    lookahead_days: int = 21
    drive_ids: list[int] = Field(default_factory=list)
    enable_discovery: bool = True
    discovery_popularity: float = 1.0
    discovery_vote_count: int = 0
    discovery_max_results: int = 25
    discovery_languages: list[str] = Field(default_factory=lambda: ["en", "ko", "ja", "zh", "es"])
    missing_retention_days: int = MAKER_MONITOR_DEFAULT_MISSING_RETENTION_DAYS


class MakerMonitorShowResult(AnswerModel):
    tmdb_id: str
    name: str
    homepage: str
    season_number: int
    date: str
    first_air_year: str = ""
    poster_exists: bool
    poster_url: str = ""
    overview: str = ""
    imdb_id: str = ""
    tvdb_id: int | None = None
    external_sources: list[str] = Field(default_factory=list)
    date_source: str = ""  # "tvdb" or "tmdb": which source dated the premiere


class MakerMonitorLibraryResult(AnswerModel):
    library_name: str
    library_type: str
    total_scanned: int
    premieres_found: int
    posters_needed: int
    shows: list[MakerMonitorShowResult] = Field(default_factory=list)


class MakerDiscoveryTypeStatus(AnswerModel):
    type: str
    have: bool
    have_sources: list[str] = Field(default_factory=list)
    synced: bool = False
    synced_sources: list[str] = Field(default_factory=list)


class MakerDiscoveryItem(AnswerModel):
    name: str
    date: str
    popularity: float
    overview: str
    type: str
    homepage: str
    language: str
    poster_url: str = ""
    imdb_id: str = ""
    tvdb_id: int | None = None
    statuses: list[MakerDiscoveryTypeStatus] = Field(default_factory=list)


class MakerMonitorDiscoveryResult(AnswerModel):
    shows: list[MakerDiscoveryItem] = Field(default_factory=list)
    movies: list[MakerDiscoveryItem] = Field(default_factory=list)


class MakerMonitorRunResponse(AnswerModel):
    lookahead_days: int
    range_start: str
    range_end: str
    total_scanned: int
    total_premieres: int
    total_needed: int
    libraries: list[MakerMonitorLibraryResult]
    discovery: MakerMonitorDiscoveryResult | None = None


def _monitor_today_local() -> date:
    return today_in_app_tz()


def _parse_iso_date(value: str | None) -> date | None:
    raw = str(value or "").strip()
    if not raw:
        return None
    try:
        return datetime.strptime(raw, "%Y-%m-%d").date()
    except ValueError:
        return None


def _fetch_first_air_year(tmdb_id: str, tmdb_api_key: str) -> str:
    """Fetch the first air year for a TV show from TMDB (lightweight, best-effort fallback)."""
    try:
        payload = maker_tmdb.fetch_json(
            f"/tv/{tmdb_id}",
            {"api_key": tmdb_api_key, "language": "en-US"},
            "first air year",
        )
    except maker_tmdb.TmdbUpstreamError:
        return ""
    first_air_date = str(payload.get("first_air_date") or "")
    return first_air_date[:4] if len(first_air_date) >= 4 else ""


def _merge_recent_missing_items(
    current_results: list[MakerMonitorLibraryResult],
    previous_payload: dict[str, Any],
    reference_today: date,
    retention_days: int,
    fresh_dates: dict[tuple[str, int], str] | None = None,
    scanned_tmdb_ids: dict[tuple[str, str], set[str]] | None = None,
    scanned_seasons: dict[tuple[str, str], dict[str, set[int]]] | None = None,
    tmdb_api_key: str = "",
    tvdb_credentials: tuple[str, str] = ("", ""),
) -> tuple[int, int]:
    # fresh_dates: mapping of (tmdb_id, season_number) -> air_date string from current scan results
    # scanned_tmdb_ids: mapping of (library_name, library_type) -> set of tmdb_ids found on disk this run
    if not isinstance(previous_payload, dict):
        return 0, 0

    previous_run_date = _parse_iso_date(str(previous_payload.get("range_start") or ""))
    if not previous_run_date:
        return 0, 0

    retention_cutoff = reference_today - timedelta(days=max(0, retention_days))
    if previous_run_date < retention_cutoff:
        return 0, 0

    previous_libraries = previous_payload.get("libraries")
    if not isinstance(previous_libraries, list):
        return 0, 0

    previous_by_library: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for entry in previous_libraries:
        if not isinstance(entry, dict):
            continue
        library_name = str(entry.get("library_name") or "").strip()
        if not library_name:
            continue
        library_type = str(entry.get("library_type") or "").strip().upper()
        shows = entry.get("shows")
        if not isinstance(shows, list):
            continue
        previous_by_library[(library_name, library_type)] = [show for show in shows if isinstance(show, dict)]

    libraries_updated = 0
    items_added = 0

    for library in current_results:
        previous_shows = previous_by_library.get((library.library_name, library.library_type.upper()), [])
        if not previous_shows:
            continue

        current_keys = {(show.tmdb_id, int(show.season_number)) for show in library.shows}
        current_dates = {(show.tmdb_id, show.date) for show in library.shows if show.date}
        library_key = (library.library_name, library.library_type.upper())
        drive_scanned = scanned_tmdb_ids.get(library_key) if scanned_tmdb_ids is not None else None
        drive_inventory = scanned_seasons.get(library_key) if scanned_seasons is not None else None
        added_this_library = 0

        for previous_show in previous_shows:
            if bool(previous_show.get("poster_exists")):
                continue

            tmdb_id = str(previous_show.get("tmdb_id") or "").strip()
            # Skip if the show's file is no longer in this drive's folder
            if drive_scanned is not None and tmdb_id not in drive_scanned:
                continue
            season_raw = previous_show.get("season_number")
            season_number: int | None = None
            try:
                season_number = int(season_raw)
            except Exception:
                season_number = None
            if season_number is None:
                continue

            air_date = _parse_iso_date(str(previous_show.get("date") or ""))

            # Re-key entries saved under TMDB's ordinal numbering for year-numbered shows
            # (Shark Week's "Season 37" is this run's "Season 2026") so they compare and
            # re-check against the same numbers the fresh scan and the drive files use.
            inventory_seasons = drive_inventory.get(tmdb_id, set()) if drive_inventory is not None else set()
            prev_tvdb_raw = previous_show.get("tvdb_id")
            if season_number not in inventory_seasons and isinstance(prev_tvdb_raw, int) and prev_tvdb_raw > 0 and air_date:
                mapped = _translate_year_season(season_number, air_date.year, prev_tvdb_raw, tvdb_credentials)
                if mapped is not None:
                    season_number = mapped

            show_key = (tmdb_id, season_number)
            if not tmdb_id or show_key in current_keys:
                continue
            # Same show premiering on the same date is the same premiere however it's numbered —
            # covers the renumbering dupe even when TheTVDB can't be reached this run.
            if (tmdb_id, str(previous_show.get("date") or "")) in current_dates:
                continue

            if air_date and air_date < retention_cutoff:
                continue
            # A premiere still ahead is the fresh check's call: absent from this run, the source moved or dropped it.
            if air_date and air_date > reference_today:
                continue

            external_sources_raw = previous_show.get("external_sources")
            external_sources = []
            if isinstance(external_sources_raw, list):
                external_sources = [str(item).strip() for item in external_sources_raw if str(item).strip()]

            resolved_date = str(previous_show.get("date") or "")
            if fresh_dates is not None:
                fresh_date = fresh_dates.get((tmdb_id, season_number))
                if fresh_date:
                    resolved_date = fresh_date

            poster_exists_now = False
            if drive_inventory is not None:
                poster_exists_now = season_number in drive_inventory.get(tmdb_id, set())

            first_air_year = str(previous_show.get("first_air_year") or "")
            if not first_air_year and tmdb_api_key:
                first_air_year = _fetch_first_air_year(tmdb_id, tmdb_api_key)

            library.shows.append(
                MakerMonitorShowResult(
                    tmdb_id=tmdb_id,
                    name=str(previous_show.get("name") or "Unknown"),
                    homepage=str(previous_show.get("homepage") or tmdb.page_url("tv", tmdb_id)),
                    season_number=season_number,
                    date=resolved_date,
                    first_air_year=first_air_year,
                    poster_exists=poster_exists_now,
                    poster_url=str(previous_show.get("poster_url") or ""),
                    imdb_id=str(previous_show.get("imdb_id") or ""),
                    tvdb_id=previous_show.get("tvdb_id") if isinstance(previous_show.get("tvdb_id"), int) else None,
                    external_sources=external_sources,
                    date_source=str(previous_show.get("date_source") or ""),
                )
            )
            current_keys.add(show_key)
            added_this_library += 1

        if added_this_library > 0:
            library.shows.sort(key=lambda item: item.date)
            library.premieres_found = len(library.shows)
            library.posters_needed = sum(1 for show in library.shows if not show.poster_exists)
            libraries_updated += 1
            items_added += added_this_library

    return libraries_updated, items_added


def _parse_positive_int(value: Any, default: int) -> int:
    try:
        parsed = int(value)
        return parsed if parsed > 0 else default
    except Exception:
        return default


def _parse_non_negative_int(value: Any, default: int) -> int:
    try:
        parsed = int(value)
        return parsed if parsed >= 0 else default
    except Exception:
        return default


def _parse_bool(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in {"1", "true", "yes", "on"}:
            return True
        if lowered in {"0", "false", "no", "off", ""}:
            return False
    return default


def _sanitize_drive_ids(value: Any) -> list[int]:
    if not isinstance(value, list):
        return []

    cleaned: list[int] = []
    seen: set[int] = set()
    for item in value:
        drive_id: int | None = None
        try:
            drive_id = int(item)
        except Exception:
            drive_id = None
        if drive_id is None:
            continue
        if drive_id <= 0 or drive_id in seen:
            continue
        seen.add(drive_id)
        cleaned.append(drive_id)
    return cleaned


def _sanitize_monitor_config(payload: Any) -> MakerMonitorConfig:
    defaults = MakerMonitorConfig()
    if not isinstance(payload, dict):
        return defaults

    data: dict[str, Any] = {
        "drive_ids": _sanitize_drive_ids(payload.get("drive_ids")),
    }

    if payload.get("tmdb_api_key") is not None:
        data["tmdb_api_key"] = str(payload.get("tmdb_api_key")).strip()

    data["lookahead_days"] = _parse_positive_int(payload.get("lookahead_days"), defaults.lookahead_days)
    data["missing_retention_days"] = _parse_non_negative_int(
        payload.get("missing_retention_days"),
        defaults.missing_retention_days,
    )
    data["enable_discovery"] = _parse_bool(payload.get("enable_discovery"), defaults.enable_discovery)
    data["discovery_vote_count"] = _parse_non_negative_int(payload.get("discovery_vote_count"), defaults.discovery_vote_count)
    data["discovery_max_results"] = _parse_positive_int(payload.get("discovery_max_results"), defaults.discovery_max_results)

    try:
        popularity = float(payload.get("discovery_popularity", defaults.discovery_popularity))
        data["discovery_popularity"] = popularity if popularity >= 0 else defaults.discovery_popularity
    except Exception:
        data["discovery_popularity"] = defaults.discovery_popularity

    raw_languages = payload.get("discovery_languages")
    if isinstance(raw_languages, list):
        seen: set[str] = set()
        cleaned: list[str] = []
        for language in raw_languages:
            lang = str(language or "").strip().lower()
            if not lang or lang in seen:
                continue
            seen.add(lang)
            cleaned.append(lang)
        data["discovery_languages"] = cleaned

    return MakerMonitorConfig(**{**defaults.model_dump(), **data})


def _get_monitor_config(db: Session) -> MakerMonitorConfig:
    setting = get_setting(db, SETTING_MAKER_MONITOR_CONFIG)
    if not setting or not setting.value:
        return MakerMonitorConfig()

    try:
        payload = json.loads(setting.value)
    except Exception:
        log_warning(LogTags.MONITOR, "Invalid maker monitor config payload; using defaults")
        return MakerMonitorConfig()

    return _sanitize_monitor_config(payload)


def _get_monitor_last_result(db: Session) -> dict[str, Any]:
    setting = get_setting(db, SETTING_MAKER_MONITOR_LAST_RESULT)
    if not setting or not setting.value:
        return {}

    try:
        payload = json.loads(setting.value)
    except Exception:
        log_warning(LogTags.MONITOR, "Invalid maker monitor last-result payload; ignoring")
        return {}

    return payload if isinstance(payload, dict) else {}


class MonitorRemindChoice(BaseModel):
    days: int
    on: str


class MonitorAlert(BaseModel):
    """Whether a premiere with no poster is counted and listed in the summary: counted, dismissed, or held until its reminder day."""
    state: Literal["on", "dismissed", "later"]
    remind_on: str
    remind_choices: list[MonitorRemindChoice]


class MonitorShowWithAlert(MakerMonitorShowResult):
    alert: MonitorAlert | None = None  # only a premiere with no poster yet has one


class MonitorLibraryWithAlerts(MakerMonitorLibraryResult):
    shows: list[MonitorShowWithAlert] = Field(default_factory=list)


class MonitorResultWithAlerts(MakerMonitorRunResponse):
    libraries: list[MonitorLibraryWithAlerts]


class MonitorAlertRefused(Exception):
    """An alert change that cannot be made; the text says why."""


def _quiet_key(library_name: str, library_type: str, tmdb_id: str, season_number: int) -> str:
    return json.dumps([library_name, library_type.upper(), tmdb_id, season_number])


def _get_monitor_quiet(db: Session) -> dict[str, dict[str, Any]]:
    setting = get_setting(db, SETTING_MAKER_MONITOR_QUIET)
    if not setting or not setting.value:
        return {}
    try:
        payload = json.loads(setting.value)
    except Exception:
        payload = None
    if not isinstance(payload, dict):
        log_warning(LogTags.MONITOR, "Invalid maker monitor quiet list; ignoring")
        return {}
    return {str(key): entry for key, entry in payload.items() if isinstance(entry, dict)}


def _needed_shows(last_result: dict[str, Any]) -> Iterator[tuple[str, dict[str, Any]]]:
    """Each premiere of a saved result with no poster yet, under its quiet-list key."""
    libraries = last_result.get("libraries")
    for library in libraries if isinstance(libraries, list) else []:
        shows = library.get("shows") if isinstance(library, dict) else None
        for show in shows if isinstance(shows, list) else []:
            if not isinstance(show, dict) or show.get("poster_exists"):
                continue
            try:
                season_number = int(show.get("season_number"))
            except (TypeError, ValueError):
                continue
            yield _quiet_key(
                str(library.get("library_name") or ""),
                str(library.get("library_type") or ""),
                str(show.get("tmdb_id") or ""),
                season_number,
            ), show


def _monitor_alert(entry: dict[str, Any] | None, premiere: date | None, today: date) -> MonitorAlert:
    choices = [
        MonitorRemindChoice(days=days, on=(premiere - timedelta(days=days)).isoformat())
        for days in MAKER_MONITOR_REMIND_DAYS
        if premiere is not None and premiere - timedelta(days=days) > today
    ]
    state, remind_on = "on", ""
    if entry is not None:
        remind_days = entry.get("remind_days")
        if not isinstance(remind_days, int):
            state = "dismissed"
        elif premiere is not None and premiere - timedelta(days=remind_days) > today:
            state, remind_on = "later", (premiere - timedelta(days=remind_days)).isoformat()
    return MonitorAlert(state=state, remind_on=remind_on, remind_choices=choices)


def _quieted(quiet: dict[str, dict[str, Any]], key: str, premiere: str | None, today: date) -> bool:
    return key in quiet and _monitor_alert(quiet[key], _parse_iso_date(premiere), today).state != "on"


def monitor_result_with_alerts(db: Session) -> MonitorResultWithAlerts | None:
    """The last result, each premiere with no poster carrying its alert. None until a run has saved one."""
    last_result = _get_monitor_last_result(db)
    if not last_result:
        return None
    quiet = _get_monitor_quiet(db)
    today = _monitor_today_local()
    for key, show in _needed_shows(last_result):
        show["alert"] = _monitor_alert(quiet.get(key), _parse_iso_date(show.get("date")), today).model_dump()
    return MonitorResultWithAlerts.model_validate(last_result)


def monitor_needed_count(db: Session) -> int:
    """The last result's posters needed, less the premieres dismissed or still waiting for their reminder day."""
    last_result = _get_monitor_last_result(db)
    total = last_result.get("total_needed")
    if not isinstance(total, int):
        return 0
    quiet = _get_monitor_quiet(db)
    today = _monitor_today_local()
    quieted = sum(1 for key, show in _needed_shows(last_result) if _quieted(quiet, key, show.get("date"), today))
    return max(0, total - quieted)


# One alert change at a time: each rewrites the whole quiet list
_QUIET_LOCK = threading.Lock()


def set_monitor_alert(
    db: Session,
    *,
    library_name: str,
    library_type: str,
    tmdb_id: str,
    season_number: int,
    action: str,
    remind_days: int | None = None,
) -> MonitorAlert | None:
    """Dismiss a premiere's alert, hold it until some days before the premiere, or restore it. None when the last result has no such premiere waiting for a poster."""
    with _QUIET_LOCK:
        key = _quiet_key(library_name, library_type, tmdb_id, season_number)
        waiting = dict(_needed_shows(_get_monitor_last_result(db)))
        show = waiting.get(key)
        if show is None:
            return None

        today = _monitor_today_local()
        premiere = _parse_iso_date(show.get("date"))
        quiet = _get_monitor_quiet(db)
        if action == "restore":
            quiet.pop(key, None)
        elif action == "later":
            if remind_days is None or remind_days < 1:
                raise MonitorAlertRefused("Pick how many days before the premiere to be reminded")
            if premiere is None or premiere - timedelta(days=remind_days) <= today:
                raise MonitorAlertRefused("That reminder day has already passed")
            quiet[key] = {"remind_days": remind_days, "date": premiere.isoformat()}
        else:
            quiet[key] = {"remind_days": None, "date": premiere.isoformat() if premiere else ""}

        # A premiere that left the results is remembered for a while, in case a later run lists it again.
        cutoff = today - timedelta(days=MAKER_MONITOR_QUIET_KEEP_DAYS)
        quiet = {
            kept: entry
            for kept, entry in quiet.items()
            if kept in waiting or (_parse_iso_date(entry.get("date")) or date.min) >= cutoff
        }
        upsert_setting(db, SETTING_MAKER_MONITOR_QUIET, json.dumps(quiet))
        db.commit()
        return _monitor_alert(quiet.get(key), premiere, today)


def _scan_library(path: str, library_name: str) -> tuple[dict[str, set[int]], set[str], dict[str, int]]:
    tv_inventory: dict[str, set[int]] = {}
    movie_ids: set[str] = set()
    tv_tvdb_ids: dict[str, int] = {}  # the drive's own {tvdb-N} tag per show
    files_seen = 0
    tmdb_tagged_files = 0

    log_info(
        LogTags.MONITOR,
        f"Library scan started: '{library_name}' at {path}",
        library=library_name,
        path=path,
    )

    folder_path = Path(path)
    if not folder_path.exists() or not folder_path.is_dir():
        log_warning(LogTags.MONITOR, f"Maker monitor path not found: {path}", library=library_name)
        return tv_inventory, movie_ids, tv_tvdb_ids

    def _on_walk_error(exc: OSError) -> None:
        log_warning(LogTags.MONITOR, f"Monitor scan walk error: {exc}", library=library_name, path=path)

    try:
        for root, _dirs, files in os.walk(folder_path, topdown=True, onerror=_on_walk_error, followlinks=False):
            for filename in files:
                files_seen += 1
                try:
                    tmdb_match = TMDB_TAG_RE.search(filename)
                    if not tmdb_match:
                        continue

                    tmdb_tagged_files += 1

                    tmdb_id = tmdb_match.group(1)
                    has_tvdb = TVDB_TAG_RE.search(filename)
                    season_match = SEASON_NUMBER_REGEX.search(filename)
                    specials_match = SPECIALS_REGEX.search(filename)

                    if has_tvdb or season_match or specials_match:
                        tv_inventory.setdefault(tmdb_id, set())
                        if has_tvdb:
                            tv_tvdb_ids.setdefault(tmdb_id, int(has_tvdb.group(1)))
                        if season_match:
                            tv_inventory[tmdb_id].add(int(season_match.group(1)))
                        elif specials_match:
                            tv_inventory[tmdb_id].add(0)
                    else:
                        movie_ids.add(tmdb_id)
                except Exception as exc:
                    log_warning(LogTags.MONITOR, f"Monitor scan skipped file due to parse error: {exc}", library=library_name, file=filename, root=root)
    except Exception as exc:
        log_error(LogTags.MONITOR, f"Monitor scan failed traversing library: {exc}\n{traceback.format_exc()}", library=library_name, path=path)
        return {}, set(), {}

    log_info(
        LogTags.MONITOR,
        (
            f"Library scan complete: '{library_name}' | files={files_seen} | tmdb_tagged={tmdb_tagged_files} "
            f"| unique_shows={len(tv_inventory)} | unique_movies={len(movie_ids)}"
        ),
        library=library_name,
        files_seen=files_seen,
        tmdb_tagged_files=tmdb_tagged_files,
        unique_shows=len(tv_inventory),
        unique_movies=len(movie_ids),
    )

    return tv_inventory, movie_ids, tv_tvdb_ids


def _translate_year_season(
    tmdb_season: int,
    air_year: int,
    tvdb_id: int,
    tvdb_credentials: tuple[str, str],
) -> int | None:
    """TheTVDB's number for a TMDB ordinal season, for shows TVDB numbers by year.

    Drive files follow Sonarr/TVDB naming, so Shark Week's posters say "Season 1988" while TMDB
    calls that season 1. Maps by the premiere's air year first, ordinal position as a fallback.
    Returns None when the show isn't year-numbered or TVDB can't answer.
    """
    api_key, pin = tvdb_credentials
    if tmdb_season <= 0 or not api_key:
        return None
    try:
        rows = tvdb.fetch_series_seasons(tvdb_id=tvdb_id, api_key=api_key, pin=pin)
    except tvdb.TvdbError as exc:
        log_warning(LogTags.MONITOR, f"TheTVDB season lookup failed for tvdb-{tvdb_id} ({exc}); keeping TMDB season number")
        return None
    numbers = sorted(r["number"] for r in rows if isinstance(r.get("number"), int) and r["number"] > 0)
    if not numbers or max(numbers) < 1900:
        return None
    if air_year in numbers:
        return air_year
    if tmdb_season <= len(numbers):
        return numbers[tmdb_season - 1]
    return None


class SourceTally:
    """Thread-safe count of which source answered each premiere check, for the progress lines."""

    _NAMES = (("tvdb", "TheTVDB"), ("tmdb", "TMDB"))

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.counts: dict[str, int] = {"tvdb": 0, "tmdb": 0, "skipped_ended": 0}

    def add(self, source: str) -> None:
        with self._lock:
            self.counts[source] = self.counts.get(source, 0) + 1

    def summary(self) -> str:
        with self._lock:
            return " ".join(f"{key}={count}" for key, count in self.counts.items() if count) or "none yet"

    def label(self) -> str:
        with self._lock:
            used = [name for key, name in self._NAMES if self.counts.get(key)]
        return " + ".join(used) or "TMDB"


_ENDED_STATUSES = {"ended", "canceled", "cancelled"}


class StatusCache:
    """Shows TheTVDB/TMDB call finished, so a daily run skips them until their rolling re-check.

    One entry per (source, id): the status, the next-aired date seen with it, and when to look
    again. Only an ended show with nothing dated ahead is ever skipped; a revival flips the status
    back on its next re-check. First sightings are staggered so re-checks spread across days.
    """

    def __init__(self, entries: dict[str, dict[str, Any]] | None = None) -> None:
        self._lock = threading.Lock()
        self._entries: dict[str, dict[str, Any]] = dict(entries or {})
        self._touched: set[str] = set()

    @classmethod
    def load(cls, db: Session) -> "StatusCache":
        setting = get_setting(db, SETTING_MAKER_MONITOR_STATUS_CACHE)
        if not setting or not setting.value:
            return cls()
        try:
            payload = json.loads(setting.value)
        except Exception:
            payload = None
        if not isinstance(payload, dict):
            log_warning(LogTags.MONITOR, "Invalid maker monitor status cache; starting fresh")
            return cls()
        return cls({str(key): value for key, value in payload.items() if isinstance(value, dict)})

    @staticmethod
    def _key(source: str, show_id: int | str | None) -> str | None:
        return f"{source}:{show_id}" if show_id else None

    def skip(self, source: str, show_id: int | str | None, today: date) -> bool:
        key = self._key(source, show_id)
        if not key:
            return False
        with self._lock:
            entry = self._entries.get(key)
            if not entry:
                return False
            self._touched.add(key)
        if str(entry.get("status") or "").lower() not in _ENDED_STATUSES or entry.get("next_aired"):
            return False
        recheck = _parse_iso_date(entry.get("recheck"))
        return recheck is not None and today < recheck

    def lookback(self, source: str, show_id: int | str | None) -> date | None:
        """When a skippable show was last checked, so its re-check covers the span it sat out."""
        key = self._key(source, show_id)
        with self._lock:
            entry = self._entries.get(key) if key else None
        if not entry or str(entry.get("status") or "").lower() not in _ENDED_STATUSES or entry.get("next_aired"):
            return None
        return _parse_iso_date(entry.get("checked"))

    def record(self, source: str, show_id: int | str | None, status: str | None,
               next_aired: str | None, today: date) -> None:
        key = self._key(source, show_id)
        if not key or not status:
            return
        with self._lock:
            # A first sighting lands somewhere inside the window; a re-check gets the full window.
            days = (MAKER_MONITOR_ENDED_RECHECK_DAYS if key in self._entries
                    else 1 + zlib.crc32(key.encode()) % MAKER_MONITOR_ENDED_RECHECK_DAYS)
            self._entries[key] = {
                "status": status,
                "next_aired": next_aired or None,
                "checked": today.isoformat(),
                "recheck": (today + timedelta(days=days)).isoformat(),
            }
            self._touched.add(key)

    def prune(self) -> None:
        """Drop shows this run never saw (gone from the drives) so the cache tracks the library."""
        with self._lock:
            self._entries = {key: entry for key, entry in self._entries.items() if key in self._touched}

    def dump(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            return dict(self._entries)

    def describe(self) -> str:
        with self._lock:
            ended = sum(1 for entry in self._entries.values()
                        if str(entry.get("status") or "").lower() in _ENDED_STATUSES)
            return f"ended={ended} of {len(self._entries)} cached"


def _tmdb_premiere(payload: dict[str, Any], start_date: date, end_date: date) -> tuple[int, date] | None:
    """TMDB's next episode to air, or the last one once it has aired, when it's a season opener inside the window."""
    for field in ("next_episode_to_air", "last_episode_to_air"):
        episode = payload.get(field)
        if not isinstance(episode, dict):
            continue
        season_number = episode.get("season_number")
        if not isinstance(season_number, int) or episode.get("episode_number") != 1:
            continue
        premiere_date = _parse_iso_date(str(episode.get("air_date") or ""))
        if premiere_date is not None and start_date <= premiere_date <= end_date:
            return season_number, premiere_date
    return None


def _tvdb_premiere(
    tvdb_id: int | None,
    start_date: date,
    end_date: date,
    tvdb_credentials: tuple[str, str],
    on_outline: Callable[[int, dict[str, Any]], None] | None = None,
) -> tuple[bool, tuple[int, date] | None]:
    """When TheTVDB's newest season starts, if that lands inside the window.

    Sonarr numbers seasons TVDB's way, so this is the number the drive files use. Returns
    (answered, premiere): answered=False means TVDB couldn't say (no key, no id, error) and TMDB
    decides instead; answered=True with no premiere means nothing starts in the window.
    """
    api_key, pin = tvdb_credentials
    if not api_key or not tvdb_id:
        return False, None
    try:
        outline = tvdb.fetch_series_outline(tvdb_id=tvdb_id, api_key=api_key, pin=pin) or {}
        if outline and on_outline is not None:
            on_outline(tvdb_id, outline)
        numbered = [n for n in outline.get("season_numbers") or [] if n > 0]
        if not numbered:
            return False, None
        last_aired = _parse_iso_date(outline.get("last_aired"))
        next_aired = _parse_iso_date(outline.get("next_aired"))
        # A premiere inside the window always leaves a trace in one of these dates, so most shows stop here.
        if not ((last_aired and last_aired >= start_date) or (next_aired and start_date <= next_aired <= end_date)):
            return True, None
        # Newest season first, stepping past seasons TVDB lists but hasn't dated yet.
        for season_number in sorted(numbered, reverse=True)[:MAKER_MONITOR_TVDB_SEASON_PROBES]:
            episodes = tvdb.fetch_season_episodes(tvdb_id=tvdb_id, season_number=season_number, api_key=api_key, pin=pin)
            dated = [d for d in (_parse_iso_date(ep.get("aired")) for ep in episodes) if d]
            if not dated:
                continue
            premiere_date = min(dated)
            if start_date <= premiere_date <= end_date:
                return True, (season_number, premiere_date)
            return True, None
        return True, None
    except tvdb.TvdbError as exc:
        log_warning(LogTags.MONITOR, f"TheTVDB premiere lookup failed for tvdb-{tvdb_id} ({exc}); using TMDB", tvdb_id=tvdb_id)
        return False, None


def _check_show_status(
    tmdb_id: str,
    existing_seasons: set[int],
    tmdb_api_key: str,
    lookahead_days: int,
    tvdb_credentials: tuple[str, str] = ("", ""),
    tally: SourceTally | None = None,
    tvdb_id: int | None = None,
    status_cache: StatusCache | None = None,
) -> MakerMonitorShowResult | None:
    today = _monitor_today_local()
    end_date = today + timedelta(days=lookahead_days)
    start_date = today - timedelta(days=MAKER_MONITOR_TODAY_GRACE_DAYS)

    # An ended show with nothing dated ahead was settled on an earlier run. Only the source that
    # would decide is consulted: TMDB's "Ended" can't overrule TheTVDB when it's configured.
    if status_cache is not None:
        source, show_id = ("tvdb", tvdb_id) if tvdb_credentials[0] else ("tmdb", tmdb_id)
        if status_cache.skip(source, show_id, today):
            if tally is not None:
                tally.add("skipped_ended")
            return None
        # A re-check covers the days the show sat out, so a revival that premiered meanwhile still shows up.
        last_checked = status_cache.lookback(source, show_id)
        if last_checked is not None:
            start_date = min(start_date, last_checked)

    def remember_outline(used_id: int, outline: dict[str, Any]) -> None:
        if status_cache is not None:
            status_cache.record("tvdb", used_id, outline.get("status"), outline.get("next_aired"), today)

    # TheTVDB decides when it can (its numbering is what the drive files use). With the drive's
    # own tvdb tag, a show with nothing coming is settled here without touching TMDB at all.
    answered, premiere = _tvdb_premiere(tvdb_id, start_date, end_date, tvdb_credentials, on_outline=remember_outline)
    if answered and premiere is None:
        if tally is not None:
            tally.add("tvdb")
        return None

    path = f"/tv/{tmdb_id}"
    # append_to_response=external_ids folds the IMDb/TVDB ids into this same call
    # (free — no extra request) so the card can show them like the request cards.
    # Raises TmdbUpstreamError on failure so the run's circuit breaker can count it (vs. a legit no-premiere None).
    payload = maker_tmdb.fetch_json(
        path,
        {"api_key": tmdb_api_key, "language": "en-US", "append_to_response": tmdb.OTHER_IDS},
        "show status",
    )

    if status_cache is not None:
        next_episode = payload.get("next_episode_to_air")
        status_cache.record("tmdb", tmdb_id, payload.get("status"),
                            next_episode.get("air_date") if isinstance(next_episode, dict) else None, today)

    imdb_id, ext_tvdb_id = tmdb.other_ids(payload.get(tmdb.OTHER_IDS))

    # No usable tag on the drive: TMDB's tvdb id gets one try before TMDB's next episode decides.
    if not answered and ext_tvdb_id and ext_tvdb_id != tvdb_id:
        answered, premiere = _tvdb_premiere(ext_tvdb_id, start_date, end_date, tvdb_credentials, on_outline=remember_outline)
        if answered:
            tvdb_id = ext_tvdb_id
    tvdb_id = tvdb_id or ext_tvdb_id
    date_source = "tvdb"
    if not answered:
        premiere = _tmdb_premiere(payload, start_date, end_date)
        date_source = "tmdb"
    if tally is not None:
        tally.add(date_source)
    if premiere is None:
        return None
    season_number, premiere_date = premiere

    if date_source == "tmdb" and season_number not in existing_seasons and tvdb_id:
        mapped = _translate_year_season(season_number, premiere_date.year, tvdb_id, tvdb_credentials)
        if mapped is not None:
            log_info(
                LogTags.MONITOR,
                f"Season number mapped via TheTVDB: tmdb season {season_number} -> {mapped} (tvdb-{tvdb_id})",
                tmdb_id=tmdb_id,
                tvdb_id=tvdb_id,
            )
            season_number = mapped

    air_date = premiere_date.isoformat()
    poster_exists = season_number in existing_seasons

    name = str(payload.get("name") or "Unknown")
    first_air_date = str(payload.get("first_air_date") or "")
    first_air_year = first_air_date[:4] if len(first_air_date) >= 4 else ""
    poster_path = str(payload.get("poster_path") or "")
    poster_url = tmdb.image_url(poster_path, "w185") if poster_path else ""
    log_info(
        LogTags.MONITOR,
        (
            f"Premiere match: '{name}' (tmdb:{tmdb_id}) | season={season_number} | air_date={air_date} "
            f"| source={date_source} | poster_exists={poster_exists}"
        ),
        tmdb_id=tmdb_id,
        show=name,
        season=season_number,
        air_date=air_date,
        source=date_source,
        poster_exists=poster_exists,
    )
    return MakerMonitorShowResult(
        tmdb_id=tmdb_id,
        name=name,
        homepage=tmdb.page_url("tv", tmdb_id),
        season_number=season_number,
        date=air_date,
        first_air_year=first_air_year,
        poster_exists=poster_exists,
        poster_url=poster_url,
        overview=str(payload.get("overview") or ""),
        imdb_id=imdb_id or "",
        tvdb_id=tvdb_id,
        external_sources=[],
        date_source=date_source,
    )


def _resolve_monitor_drives(db: Session, drive_ids: list[int]) -> list[Drive]:
    if not drive_ids:
        return []

    requested = set(drive_ids)
    drives = db.query(Drive).filter(Drive.id.in_(requested)).all()
    if not drives:
        return []

    order_map = {drive_id: index for index, drive_id in enumerate(drive_ids)}
    return sorted(drives, key=lambda drive: order_map.get(int(drive.id), 10_000))


def _resolve_discovery_drives(db: Session) -> list[Drive]:
    return (
        db.query(Drive)
        .filter(Drive.subscribed.is_(True), Drive.is_deprecated.is_(False))
        .order_by(Drive.name)
        .all()
    )


def _build_inventory_by_type(selected_drives: list[Drive]) -> tuple[
    dict[str, dict[str, dict[str, set[Any]]]],
    dict[str, dict[str, set[str]]],
]:
    tv_inventory_by_type: dict[str, dict[str, dict[str, set[Any]]]] = {}
    movie_inventory_by_type: dict[str, dict[str, set[str]]] = {}

    for drive in selected_drives:
        drive_type = str(drive.style_type or "").strip().upper() or "CUSTOM"
        drive_path = drive.get_local_path()
        tv_inventory, movie_inventory, _ = _scan_library(str(drive_path), drive.name)

        tv_inventory_by_type.setdefault(drive_type, {})
        movie_inventory_by_type.setdefault(drive_type, {})

        for tmdb_id, seasons in tv_inventory.items():
            tv_inventory_by_type[drive_type].setdefault(tmdb_id, {"seasons": set(), "sources": set()})
            tv_inventory_by_type[drive_type][tmdb_id]["seasons"].update(seasons)
            tv_inventory_by_type[drive_type][tmdb_id]["sources"].add(drive.name)

        for tmdb_id in movie_inventory:
            movie_inventory_by_type[drive_type].setdefault(tmdb_id, set())
            movie_inventory_by_type[drive_type][tmdb_id].add(drive.name)

    return tv_inventory_by_type, movie_inventory_by_type


def _fetch_discovery_items(
    category: str,
    start_date: str,
    end_date: str,
    config: MakerMonitorConfig,
    my_tv_inventory_by_type: dict[str, dict[str, dict[str, set[Any]]]],
    my_movie_inventory_by_type: dict[str, dict[str, set[str]]],
    ext_tv_inventory_by_type: dict[str, dict[str, dict[str, set[Any]]]],
    ext_movie_inventory_by_type: dict[str, dict[str, set[str]]],
    breaker: "TmdbCircuitBreaker | None" = None,
) -> list[MakerDiscoveryItem]:
    if category == "tv":
        path = "/discover/tv"
        base_params = {
            "api_key": config.tmdb_api_key,
            "sort_by": "popularity.desc",
            "first_air_date.gte": start_date,
            "first_air_date.lte": end_date,
            "include_null_first_air_dates": "false",
            "vote_count.gte": config.discovery_vote_count,
        }
    else:
        path = "/discover/movie"
        base_params = {
            "api_key": config.tmdb_api_key,
            "sort_by": "popularity.desc",
            "primary_release_date.gte": start_date,
            "primary_release_date.lte": end_date,
            "vote_count.gte": config.discovery_vote_count,
        }

    all_results_map: dict[int, dict[str, Any]] = {}
    langs_to_search = config.discovery_languages if config.discovery_languages else [None]

    for lang in langs_to_search:
        params = base_params.copy()
        if lang:
            params["with_original_language"] = lang
        params["page"] = 1
        lang_key = str(lang or "ALL").upper()
        count_raw = 0
        count_kept = 0
        max_pop_seen = 0.0

        try:
            payload = maker_tmdb.fetch_json(path, params, f"discovery ({category}/{lang_key})")
        except maker_tmdb.TmdbUpstreamError as err:
            if breaker is not None:
                breaker.record_failure(err.reason)
                if breaker.tripped:
                    raise MonitorAborted(breaker.abort_message())
            continue
        if breaker is not None:
            breaker.record_success()

        results = payload.get("results")
        if not isinstance(results, list):
            continue

        count_raw = len(results)

        for item in results[: config.discovery_max_results]:
            if not isinstance(item, dict):
                continue
            popularity = float(item.get("popularity") or 0)
            if popularity > max_pop_seen:
                max_pop_seen = popularity
            if popularity < config.discovery_popularity:
                continue
            item_id = item.get("id")
            if isinstance(item_id, int):
                all_results_map[item_id] = item
                count_kept += 1

        log_info(
            LogTags.MONITOR,
            (
                f"Discovery language complete: category={category} language={lang_key} "
                f"| returned={count_raw} | kept={count_kept} | max_popularity={max_pop_seen:.2f}"
            ),
            category=category,
            language=lang_key,
            api_returned=count_raw,
            kept=count_kept,
            max_popularity=max_pop_seen,
        )

    final_items = list(all_results_map.values())
    final_items.sort(key=lambda row: float(row.get("popularity") or 0), reverse=True)

    active_types = sorted(
        ({key for key in my_tv_inventory_by_type.keys()} | {key for key in my_movie_inventory_by_type.keys()})
        | ({key for key in ext_tv_inventory_by_type.keys()} | {key for key in ext_movie_inventory_by_type.keys()})
    )
    discovery_results: list[MakerDiscoveryItem] = []

    is_movie = category == "movie"
    for item in final_items:
        tmdb_id = str(item.get("id") or "").strip()
        if not tmdb_id:
            continue

        title = str(item.get("title") if is_movie else item.get("name") or "Unknown")
        release_date = str(item.get("release_date") if is_movie else item.get("first_air_date") or "")

        statuses: list[MakerDiscoveryTypeStatus] = []
        for drive_type in active_types:
            have_sources: list[str] = []
            synced_sources: list[str] = []

            if is_movie:
                my_sources = my_movie_inventory_by_type.get(drive_type, {}).get(tmdb_id, set())
                ext_sources = ext_movie_inventory_by_type.get(drive_type, {}).get(tmdb_id, set())
                if my_sources:
                    have_sources = sorted(str(source) for source in my_sources)
                if ext_sources:
                    synced_sources = sorted(str(source) for source in ext_sources)
            else:
                my_entry = my_tv_inventory_by_type.get(drive_type, {}).get(tmdb_id)
                ext_entry = ext_tv_inventory_by_type.get(drive_type, {}).get(tmdb_id)
                if my_entry and 1 in my_entry.get("seasons", set()):
                    have_sources = sorted(str(source) for source in my_entry.get("sources", set()))
                if ext_entry and 1 in ext_entry.get("seasons", set()):
                    synced_sources = sorted(str(source) for source in ext_entry.get("sources", set()))

            statuses.append(
                MakerDiscoveryTypeStatus(
                    type=drive_type,
                    have=bool(have_sources),
                    have_sources=have_sources,
                    synced=bool(synced_sources),
                    synced_sources=synced_sources,
                )
            )

        discovery_results.append(
            MakerDiscoveryItem(
                name=title,
                date=release_date,
                popularity=float(item.get("popularity") or 0),
                overview=str(item.get("overview") or ""),
                type="Movie" if is_movie else "Series",
                homepage=tmdb.page_url("movie" if is_movie else "tv", tmdb_id),
                language=str(item.get("original_language") or "en").upper(),
                poster_url=(
                    tmdb.image_url(item.get("poster_path"), "w185")
                    if item.get("poster_path") else ""
                ),
                statuses=statuses,
            )
        )

    # discover/* doesn't return external ids, so fetch IMDb/TVDB ids in parallel
    # (bounded by discovery_max_results) so discovery cards can show the external
    # links like the request cards. Best-effort — maker_tmdb.fetch_other_ids never raises.
    if discovery_results:
        media_type = "movie" if is_movie else "tv"
        with ThreadPoolExecutor(max_workers=6) as pool:
            futs: dict[Any, int] = {}
            for idx, dres in enumerate(discovery_results):
                try:
                    tid = int(dres.homepage.rsplit("/", 1)[-1])
                except ValueError:
                    continue
                futs[pool.submit(maker_tmdb.fetch_other_ids, tid, media_type, config.tmdb_api_key)] = idx
            for fut in as_completed(futs):
                imdb_id, tvdb_id = fut.result()
                if imdb_id:
                    discovery_results[futs[fut]].imdb_id = imdb_id
                if tvdb_id:
                    discovery_results[futs[fut]].tvdb_id = tvdb_id

    return discovery_results


MAKER_MONITOR_TMDB_ABORT_THRESHOLD = 8  # consecutive TMDB failures before a run gives up


class MonitorRefused(Exception):
    """A run that stops before it scans; the text says why."""


class MonitorAborted(Exception):
    """Raised to stop a monitor run early — e.g. the TMDB circuit breaker tripped during an outage."""


class TmdbCircuitBreaker:
    """Trips a run after N consecutive TMDB failures so an outage aborts fast instead of grinding through every item."""

    def __init__(self, max_consecutive: int = MAKER_MONITOR_TMDB_ABORT_THRESHOLD) -> None:
        self.max_consecutive = max_consecutive
        self.consecutive = 0
        self.total_failures = 0
        self.last_reason = ""

    def record_success(self) -> None:
        self.consecutive = 0

    def record_failure(self, reason: str) -> None:
        self.consecutive += 1
        self.total_failures += 1
        self.last_reason = reason

    @property
    def tripped(self) -> bool:
        return self.consecutive >= self.max_consecutive

    def abort_message(self) -> str:
        return (
            f"Aborted Maker Monitor: {self.consecutive} TMDB requests failed in a row "
            f"({self.last_reason}) — the API appears to be down. Try again later."
        )


def _send_monitor_summary_notification(
    db: Session,
    response: MakerMonitorRunResponse,
    resolved_config: MakerMonitorConfig,
    selected_drives: list[Drive],
) -> None:
    """Send a single combined Discord summary for a completed Maker Monitor scan.

    Replicates the original per-library report format (show lists with icons, links,
    season numbers, dates) for all libraries combined into one message.
    """
    folders = "\n".join(
        f"• {drive.name} ({str(drive.style_type or '').strip().upper() or 'CUSTOM'})" for drive in selected_drives
    ) or "• None"

    # Build per-library show lists in the same format as the original per-library notifications
    description_parts: list[str] = [
        f"**Upcoming Seasons:**\n**Scanning My Folders:** {folders}\n**Timeframe:** Next {resolved_config.lookahead_days} Days  ·  **Total Scanned:** {response.total_scanned}"
    ]
    max_items = 25
    quiet = _get_monitor_quiet(db)
    today = _monitor_today_local()
    premieres = needed = 0
    for lib in response.libraries:
        # A premiere dismissed or held for a later reminder stays out of the summary and its counts
        shows_to_report = sorted(
            (
                show for show in lib.shows
                if show.poster_exists
                or not _quieted(quiet, _quiet_key(lib.library_name, lib.library_type, show.tmdb_id, show.season_number), show.date, today)
            ),
            key=lambda item: item.date,
        )
        premieres += len(shows_to_report)
        needed += sum(1 for show in shows_to_report if not show.poster_exists)

        description_parts.append(f"📂 **{lib.library_name}** ({lib.library_type})")

        lines: list[str] = []
        for show in shows_to_report[:max_items]:
            icon = "✅" if show.poster_exists else "🎨"
            ext_text = " (👥 Synced)" if show.external_sources else ""
            season_text = "Specials" if show.season_number == 0 else f"S{show.season_number:02d}"
            lines.append(
                f"{icon} **[{show.name}]({show.homepage})** ({season_text}){ext_text}\n`{show.date}`"
            )

        if len(shows_to_report) > max_items:
            lines.append(f"\n...and {len(shows_to_report) - max_items} more items.")
        if not lines:
            lines.append("_No upcoming premieres found._")

        description_parts.append("\n".join(lines))

    fields: list[dict[str, Any]] = [
        {"name": "🔎 Premieres", "value": f"{premieres} Found", "inline": False},
        {"name": "🎨 Action", "value": f"{needed} Needed", "inline": False},
    ]

    send_notification(
        db,
        feature_key="maker_monitor",
        event_type="info",
        title="Posters Needed",
        description="\n\n".join(description_parts),
        fields=fields,
        color=16750592 if needed > 0 else 5025616,
        footer_text="Season Monitor Script",
    )


def _send_monitor_error_notification(db: Session, exc: Exception) -> None:
    send_notification(
        db,
        feature_key="maker_monitor",
        event_type="error",
        title="Maker Monitor Failed",
        description=str(exc),
        fields=[],
        color=0xF44336,
    )
    send_major_error_notification(
        db,
        source="maker_monitor",
        message=str(exc),
    )


def run_maker_monitor_scan_internal(
    db: Session,
    *,
    resolved_config: MakerMonitorConfig,
    persist_config: bool,
    notify_discord: bool,
    progress_callback: Callable[[int, str], None] | None = None,
) -> MakerMonitorRunResponse:
    effective_tmdb_key = tmdb.saved_key(db)
    if not effective_tmdb_key:
        log_warning(LogTags.API, "Maker Tools monitor blocked: TMDB API key is not configured")
        raise MonitorRefused("TMDB API key is not configured. Add it in Settings → General → API Keys.")
    # Propagate the resolved key so all downstream helpers use the correct value
    resolved_config = resolved_config.model_copy(update={"tmdb_api_key": effective_tmdb_key})
    if not resolved_config.drive_ids:
        raise MonitorRefused("At least one monitor drive is required")

    selected_drives = _resolve_monitor_drives(db, resolved_config.drive_ids)
    if not selected_drives:
        raise MonitorRefused("No valid selected drives found")

    if progress_callback:
        progress_callback(5, "Preparing monitor inventory...")

    my_tv_inventory_by_type, my_movie_inventory_by_type = _build_inventory_by_type(selected_drives)

    if progress_callback:
        progress_callback(12, "Monitor inventory ready")

    if persist_config:
        try:
            upsert_setting(db, SETTING_MAKER_MONITOR_CONFIG, resolved_config.model_dump_json())
            db.commit()
        except Exception as exc:
            db.rollback()
            log_error(LogTags.MONITOR, f"Failed persisting monitor config during run: {exc}\n{traceback.format_exc()}")
            raise MonitorRefused("Failed to save monitor configuration")

    status_cache = StatusCache.load(db)
    log_info(
        LogTags.MONITOR,
        (
            f"{LogIcons.START} Maker monitor scan started | drives={len(selected_drives)} "
            f"| lookahead_days={resolved_config.lookahead_days} | retention_days={resolved_config.missing_retention_days} "
            f"| status cache: {status_cache.describe()}"
        ),
        drives=len(selected_drives),
        lookahead_days=resolved_config.lookahead_days,
    )

    library_results: list[MakerMonitorLibraryResult] = []
    discovery_result: MakerMonitorDiscoveryResult | None = None
    total_scanned = 0
    total_premieres = 0
    total_needed = 0
    scanned_tmdb_ids: dict[tuple[str, str], set[str]] = {}
    scanned_seasons: dict[tuple[str, str], dict[str, set[int]]] = {}
    breaker = TmdbCircuitBreaker()  # abort the whole run if TMDB fails too many times in a row
    # Fetched once here so the pooled premiere checks never touch the db session.
    tvdb_credentials = tvdb.get_tvdb_credentials(db)

    total_drives = max(1, len(selected_drives))
    drive_progress_start = 15
    drive_progress_end = 75

    for drive_index, drive in enumerate(selected_drives, start=1):
        try:
            if progress_callback:
                progress_callback(
                    drive_progress_start + int(((drive_index - 1) / total_drives) * (drive_progress_end - drive_progress_start)),
                    f"Scanning drive {drive_index}/{total_drives}: {drive.name}",
                )

            drive_path = drive.get_local_path()
            drive_type = str(drive.style_type or "").strip().upper() or "CUSTOM"
            log_info(
                LogTags.MONITOR,
                f"Drive scan started: '{drive.name}' [{drive_type}] at {drive_path}",
                drive_id=drive.id,
                drive_name=drive.name,
                style_type=drive_type,
                path=str(drive_path),
            )
            tv_inventory, _, tv_tvdb_ids = _scan_library(str(drive_path), drive.name)
            scanned_tmdb_ids[(drive.name, drive_type)] = set(tv_inventory.keys())
            scanned_seasons[(drive.name, drive_type)] = tv_inventory
            shows: list[MakerMonitorShowResult] = []
            tmdb_ids = list(tv_inventory.keys())
            total_tmdb_ids = len(tmdb_ids)
            progress_step = max(1, total_tmdb_ids // 10) if total_tmdb_ids > 0 else 1
            tally = SourceTally()
            planned_source = "TheTVDB (TMDB fallback)" if tvdb_credentials[0] else "TMDB"

            log_info(
                LogTags.MONITOR,
                (
                    f"Premiere checks started: '{drive.name}' | candidates={total_tmdb_ids} "
                    f"| source={planned_source} | lookahead_days={resolved_config.lookahead_days}"
                ),
                drive_id=drive.id,
                drive_name=drive.name,
                total_candidates=total_tmdb_ids,
                source=planned_source,
                lookahead_days=resolved_config.lookahead_days,
            )

            # Each premiere check is an independent lookup (ids come from the filenames), so
            # run them in a small thread pool — a big library otherwise takes minutes. Results
            # are consumed here on the main thread so the circuit breaker and progress stay
            # single-threaded; the TVDB and TMDB buckets pace the calls themselves.
            with ThreadPoolExecutor(max_workers=MAKER_MONITOR_WORKERS) as pool:
                future_to_id = {
                    pool.submit(
                        _check_show_status,
                        tmdb_id,
                        seasons,
                        resolved_config.tmdb_api_key,
                        resolved_config.lookahead_days,
                        tvdb_credentials,
                        tally,
                        tvdb_id=tv_tvdb_ids.get(tmdb_id),
                        status_cache=status_cache,
                    ): tmdb_id
                    for tmdb_id, seasons in tv_inventory.items()
                }
                index = 0
                for future in as_completed(future_to_id):
                    index += 1
                    tmdb_id = future_to_id[future]
                    try:
                        show_result = future.result()
                        breaker.record_success()
                    except maker_tmdb.TmdbUpstreamError as err:
                        # A 429 is rate-limiting, not an outage — skip this show but
                        # don't let it trip the abort (the fetch already backed off).
                        if err.status == 429:
                            continue
                        breaker.record_failure(err.reason)
                        if breaker.tripped:
                            for pending in future_to_id:
                                pending.cancel()
                            msg = breaker.abort_message()
                            log_error(LogTags.MONITOR, msg)
                            raise MonitorAborted(msg)
                        continue
                    if show_result and not show_result.poster_exists:
                        ext_sources: list[str] = []
                        type_inventory = my_tv_inventory_by_type.get(drive_type, {})
                        synced_entry = type_inventory.get(tmdb_id)
                        if synced_entry and show_result.season_number in synced_entry.get("seasons", set()):
                            ext_sources = sorted(
                                source
                                for source in synced_entry.get("sources", set())
                                if str(source) != str(drive.name)
                            )
                        show_result.external_sources = ext_sources
                    if show_result:
                        shows.append(show_result)

                    if index % progress_step == 0 or index == total_tmdb_ids:
                        log_info(
                            LogTags.MONITOR,
                            (
                                f"Premiere checks: '{drive.name}' | checked={index}/{total_tmdb_ids} "
                                f"| via {tally.summary()} | matches={len(shows)}"
                            ),
                            drive_id=drive.id,
                            drive_name=drive.name,
                            checked=index,
                            total=total_tmdb_ids,
                            sources=dict(tally.counts),
                            matches=len(shows),
                        )

                        if progress_callback and total_tmdb_ids > 0:
                            drive_base = drive_progress_start + int(((drive_index - 1) / total_drives) * (drive_progress_end - drive_progress_start))
                            drive_cap = drive_progress_start + int((drive_index / total_drives) * (drive_progress_end - drive_progress_start))
                            drive_percent = drive_base + int((index / total_tmdb_ids) * max(1, drive_cap - drive_base))
                            progress_callback(
                                drive_percent,
                                f"Checking {tally.label()} ({index}/{total_tmdb_ids}) for {drive.name}",
                            )

            shows.sort(key=lambda item: item.date)
            scanned = len(tv_inventory)
            premieres = len(shows)
            needed = sum(1 for item in shows if not item.poster_exists)

            total_scanned += scanned
            total_premieres += premieres
            total_needed += needed

            library_results.append(
                MakerMonitorLibraryResult(
                    library_name=drive.name,
                    library_type=drive_type,
                    total_scanned=scanned,
                    premieres_found=premieres,
                    posters_needed=needed,
                    shows=shows,
                )
            )

            if progress_callback:
                progress_callback(
                    drive_progress_start + int((drive_index / total_drives) * (drive_progress_end - drive_progress_start)),
                    f"Completed drive {drive_index}/{total_drives}: {drive.name}",
                )

            log_info(
                LogTags.MONITOR,
                (
                    f"Drive scan complete: '{drive.name}' | scanned={scanned} | via {tally.summary()} "
                    f"| premieres={premieres} | needed={needed}"
                ),
                drive_id=drive.id,
                drive_name=drive.name,
                scanned=scanned,
                sources=dict(tally.counts),
                premieres=premieres,
                needed=needed,
            )
        except MonitorAborted:
            raise  # circuit breaker tripped — abort the whole run, don't fall through to the next drive
        except Exception as exc:
            log_error(
                LogTags.MONITOR,
                f"Monitor scan failed for drive '{drive.name}': {exc}\n{traceback.format_exc()}",
                drive_id=drive.id,
                drive_name=drive.name,
            )

    if resolved_config.enable_discovery:
        if progress_callback:
            progress_callback(80, "Running discovery scan...")

        start_date = _monitor_today_local()
        end_date = start_date + timedelta(days=resolved_config.lookahead_days)

        discovery_drives = _resolve_discovery_drives(db)
        if not discovery_drives:
            discovery_drives = selected_drives
            log_warning(LogTags.MONITOR, "No active subscribed drives found for discovery; falling back to monitor drives")

        log_info(
            LogTags.MONITOR,
            f"Discovery inventory build started | drives={len(discovery_drives)}",
            discovery_drives=len(discovery_drives),
        )

        selected_drive_ids = {int(drive.id) for drive in selected_drives}
        external_discovery_drives = [drive for drive in discovery_drives if int(drive.id) not in selected_drive_ids]
        ext_tv_inventory_by_type, ext_movie_inventory_by_type = _build_inventory_by_type(external_discovery_drives)

        discovery_shows = _fetch_discovery_items(
            category="tv",
            start_date=start_date.isoformat(),
            end_date=end_date.isoformat(),
            config=resolved_config,
            my_tv_inventory_by_type=my_tv_inventory_by_type,
            my_movie_inventory_by_type=my_movie_inventory_by_type,
            ext_tv_inventory_by_type=ext_tv_inventory_by_type,
            ext_movie_inventory_by_type=ext_movie_inventory_by_type,
            breaker=breaker,
        )
        discovery_movies = _fetch_discovery_items(
            category="movie",
            start_date=start_date.isoformat(),
            end_date=end_date.isoformat(),
            config=resolved_config,
            my_tv_inventory_by_type=my_tv_inventory_by_type,
            my_movie_inventory_by_type=my_movie_inventory_by_type,
            ext_tv_inventory_by_type=ext_tv_inventory_by_type,
            ext_movie_inventory_by_type=ext_movie_inventory_by_type,
            breaker=breaker,
        )
        discovery_result = MakerMonitorDiscoveryResult(shows=discovery_shows, movies=discovery_movies)

        if progress_callback:
            progress_callback(92, "Discovery scan complete")

        log_info(
            LogTags.MONITOR,
            f"Discovery scan complete | series={len(discovery_shows)} | movies={len(discovery_movies)}",
            discovery_series=len(discovery_shows),
            discovery_movies=len(discovery_movies),
        )


    previous_result_payload = _get_monitor_last_result(db)
    if progress_callback:
        progress_callback(95, "Merging retained missing items...")

    today = _monitor_today_local()

    # Build a map of (tmdb_id, season_number) -> air_date from all fresh scan results
    # so carryover items in libraries that missed a show can use the up-to-date air date
    fresh_dates: dict[tuple[str, int], str] = {}
    for lib in library_results:
        for show in lib.shows:
            key = (show.tmdb_id, int(show.season_number))
            if key not in fresh_dates and show.date:
                fresh_dates[key] = show.date

    merged_library_count, merged_item_count = _merge_recent_missing_items(
        current_results=library_results,
        previous_payload=previous_result_payload,
        reference_today=today,
        retention_days=resolved_config.missing_retention_days,
        fresh_dates=fresh_dates,
        scanned_tmdb_ids=scanned_tmdb_ids,
        scanned_seasons=scanned_seasons,
        tmdb_api_key=resolved_config.tmdb_api_key,
        tvdb_credentials=tvdb_credentials,
    )

    if merged_item_count > 0:
        log_info(
            LogTags.MONITOR,
            (
                f"Merged missing carryover items | libraries={merged_library_count} | items_added={merged_item_count} "
                f"| retention_days={resolved_config.missing_retention_days}"
            ),
            libraries_updated=merged_library_count,
            items_added=merged_item_count,
            retention_days=resolved_config.missing_retention_days,
        )

    total_premieres = sum(library.premieres_found for library in library_results)
    total_needed = sum(library.posters_needed for library in library_results)

    response = MakerMonitorRunResponse(
        lookahead_days=resolved_config.lookahead_days,
        range_start=today.isoformat(),
        range_end=(today + timedelta(days=resolved_config.lookahead_days)).isoformat(),
        total_scanned=total_scanned,
        total_premieres=total_premieres,
        total_needed=total_needed,
        libraries=library_results,
        discovery=discovery_result,
    )

    log_success(
        LogTags.MONITOR,
        (
            f"{LogIcons.SUCCESS} Maker monitor scan complete | scanned={total_scanned} "
            f"| premieres={total_premieres} | needed={total_needed}"
        ),
        total_scanned=total_scanned,
        total_premieres=total_premieres,
        total_needed=total_needed,
    )

    try:
        upsert_setting(db, SETTING_MAKER_MONITOR_LAST_RESULT, response.model_dump_json())
        status_cache.prune()
        upsert_setting(db, SETTING_MAKER_MONITOR_STATUS_CACHE, json.dumps(status_cache.dump()))
        db.commit()
        log_info(LogTags.MONITOR, f"Saved monitor last-result snapshot | status cache: {status_cache.describe()}")
        if progress_callback:
            progress_callback(99, "Finalizing monitor results...")
    except Exception as exc:
        db.rollback()
        log_error(LogTags.MONITOR, f"Failed to persist monitor last-result snapshot: {exc}\n{traceback.format_exc()}")

    if notify_discord:
        _send_monitor_summary_notification(db, response, resolved_config, selected_drives)

    return response


def run_maker_monitor_scan_for_schedule(db: Session) -> None:
    """Execute Maker Monitor scan from scheduler using saved configuration."""
    try:
        resolved_config = _get_monitor_config(db)
        queued_job = create_job(
            db,
            JOB_TYPE_MAKER_MONITOR,
            "Queued Maker Monitor scan (scheduled)",
        )
        job_queue.submit(
            run_maker_monitor_background_job,
            queued_job.id,
            queued_job.id,
            resolved_config.model_dump(),
            False,
            True,
            db=db,
        )
        log_info(LogTags.SCHEDULER, f"Queued scheduled Maker Monitor run as job {queued_job.id}", job_id=queued_job.id)
    except MonitorRefused as exc:
        log_warning(LogTags.SCHEDULER, f"Skipping scheduled Maker Monitor run: {exc}")
    except Exception as exc:
        log_error(LogTags.SCHEDULER, f"Scheduled Maker Monitor run failed: {exc}\n{traceback.format_exc()}")
        _send_monitor_error_notification(db, exc)
        raise


def run_maker_monitor_background_job(
    job_id: int,
    resolved_config_payload: dict[str, Any],
    persist_config: bool,
    notify_discord: bool,
) -> MakerMonitorRunResponse:
    """Run Maker Monitor in the shared job queue while updating job lifecycle."""
    task_db = SessionLocal()
    job: Job | None = None

    def _report_job_progress(progress: int, message: str) -> None:
        if not job:
            return

        current_progress = int(job.progress or 0)
        next_progress = max(current_progress, min(99, max(0, int(progress))))
        current_message = str(job.message or "")
        next_message = str(message or "").strip() or current_message

        if next_progress == current_progress and next_message == current_message:
            return

        update_job_state(
            task_db,
            job,
            progress=next_progress,
            message=next_message,
        )

    try:
        job = task_db.query(Job).filter(Job.id == job_id).first()
        if job:
            update_job_state(
                task_db,
                job,
                status=JOB_STATUS_RUNNING,
                progress=0,
                message=format_start_message("Maker Monitor scan"),
            )

        resolved_config = _sanitize_monitor_config(resolved_config_payload)
        response = run_maker_monitor_scan_internal(
            task_db,
            resolved_config=resolved_config,
            persist_config=persist_config,
            notify_discord=notify_discord,
            progress_callback=_report_job_progress,
        )

        if job:
            update_job_state(
                task_db,
                job,
                status=JOB_STATUS_COMPLETED,
                progress=100,
                message=format_complete_message("Maker Monitor scan"),
                completed_at=datetime.now(timezone.utc),
                error="",
            )

        return response
    except MonitorRefused as exc:
        if job:
            update_job_state(
                task_db,
                job,
                status=JOB_STATUS_FAILED,
                progress=100,
                error=str(exc),
                completed_at=datetime.now(timezone.utc),
            )
        raise
    except Exception as exc:
        if job:
            update_job_state(
                task_db,
                job,
                status=JOB_STATUS_FAILED,
                progress=100,
                error=str(exc),
                completed_at=datetime.now(timezone.utc),
            )
        raise
    finally:
        task_db.close()
