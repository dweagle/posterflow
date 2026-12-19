import filecmp
import html
import json
import os
import re
import shutil
import traceback

from unidecode import unidecode
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from pathvalidate import is_valid_filename, sanitize_filename

from core.logging import logger, LogTags, log_success, log_error, log_info, log_warning, log_debug, log_phase, log_section_start, log_section_end
from models.setting import get_setting, upsert_setting
from services import tmdb
from sqlalchemy.orm import Session
from util.arr.client import create_arr_client
from util.constants import illegal_chars_regex
from util.data.construct import (
    generate_title_variants,
    build_slots,
    slot_dest_name,
    SLOT_POSTER,
    SLOT_SEASON,
    SLOT_EPISODE,
    SLOT_LOGO,
    SLOT_BACKGROUND,
    SLOT_SQUARE,
)
from util.data.normalization import normalize_titles
from util.media_server.instances import instance_label, instance_type, thumb_proxy_url
from util.media_server.types import CAP_PER_LIBRARY_COLLECTIONS, IDLESS_DETAIL_LIMIT, idless_item_label
from util.poster_settings import media_server_media_source_enabled
from util.posters.assets import boxes_merged_with, get_assets_files, merge_assets
from util.posters.index import build_search_index, create_new_empty_index
from util.posters.match import match_assets_to_media, tmdb_collections_named
from util.posters.scanner import card_numbers
from util.id_providers import ID_FIELDS
from util.media_types import GROUP_TITLE_TYPES, LIBRARY_GROUPS, LIBRARY_TYPES, MEDIA_GROUPS

MediaItem = Dict[str, Any]
MediaDict = Dict[str, List[MediaItem]]
RenameProgressCallback = Callable[[int, int, str], None]
WorkflowProgressCallback = Callable[[str, int, int, str], None]


def _slots_from_files(files: List[str]) -> Dict[str, Any]:
    """Classify a matched item's (already-pruned) files into slots: first non-season file is the
    poster (later poster variants are dropped), ' - Specials' is season 0, first source wins per slot."""
    poster = None
    seasons: Dict[int, str] = {}
    for f in files:
        name = os.path.basename(f)
        if re.search(r" - Season| - Specials", name):
            if "Season" in name:
                m = re.search(r"Season (\d+)", name)
                if not m:
                    # Drive convention is "- Season 01" (space); the destination's "Season01"
                    # form is written, never read here. Name it rather than dropping it silently.
                    log_warning(
                        LogTags.RENAMER,
                        f"Skipping season poster with a non-standard name (expected '- Season NN'): {name}",
                        file=name,
                    )
                    continue
                n = int(m.group(1))
            else:
                n = 0  # ' - Specials'
            if n not in seasons:
                seasons[n] = f
        elif poster is None:
            poster = f
    return build_slots(poster=poster, seasons=seasons)


def count_artwork_slots(artwork_slots: Optional[Dict[str, Any]]) -> int:
    """How many files an item's resolved artwork holds: one per item slot, one per episode card."""
    return sum(len(v) if isinstance(v, dict) else 1 for v in (artwork_slots or {}).values())


def _placements_from_files(
    files: List[str], folder: str, asset_folders: bool, artwork_slots: Optional[Dict[str, str]] = None,
    box_slots: Optional[Dict[str, Any]] = None,
) -> List[tuple]:
    """The ordered (source_path, dest_filename, season_num, slot) work-list for a matched item.
    poster/seasons come from ``box_slots`` (authoritative — the scan already classified them, pruned
    in step with ``files``) when given, else re-derived; logo/background/square come from
    ``artwork_slots`` so artwork rides the same placement while staying out of poster-only stats."""
    if box_slots:
        slots = dict(box_slots)
        slots["seasons"] = dict(box_slots.get("seasons") or {})
    else:
        slots = _slots_from_files(files)
    # When given (even empty), artwork_slots is authoritative for logo/background/square —
    # the Include filter applies to it, while box slots carry the full set for matching.
    if artwork_slots is not None:
        for slot in (SLOT_LOGO, SLOT_BACKGROUND, SLOT_SQUARE):
            slots[slot] = artwork_slots.get(slot)
    out: List[tuple] = []
    if slots[SLOT_POSTER]:
        p = slots[SLOT_POSTER]
        out.append((p, slot_dest_name(SLOT_POSTER, os.path.splitext(p)[1], folder, asset_folders), None, SLOT_POSTER))
    for n in sorted(slots["seasons"]):
        p = slots["seasons"][n]
        out.append((p, slot_dest_name(SLOT_SEASON, os.path.splitext(p)[1], folder, asset_folders, season=n), n, SLOT_SEASON))
    for slot in (SLOT_LOGO, SLOT_BACKGROUND, SLOT_SQUARE):
        p = slots.get(slot)
        if p:
            out.append((p, slot_dest_name(slot, os.path.splitext(p)[1], folder, asset_folders), None, slot))
    # Episode cards ride with the artwork: only the ones the caller hands over are placed.
    episodes = (artwork_slots or {}).get("episodes") or {}
    for key in sorted(episodes):
        p = episodes[key]
        out.append((p, slot_dest_name(SLOT_EPISODE, os.path.splitext(p)[1], folder, asset_folders, episode=key), key, SLOT_EPISODE))
    return out


def sourced_poster_slots_from_matched(matched: MediaDict) -> Dict[int, Dict[Any, set]]:
    """Per live media item (keyed by ``id(media)``), the poster slots the subscribed drives
    currently source — ``SLOT_POSTER`` plus season numbers (0 = specials) — each mapped to the
    SOURCE file extensions. The poster mirror of ``sourced_types_from_matched`` — the renamer
    hands its own match across so a rename+cleanup run matches the library once and place/prune
    can't disagree. Unions across boxes when several match the same media.

    Extensions ride along because placement copies the source extension, so they also tell
    cleanup which placed filename is the live one (a stale ``poster.png`` beside the live
    ``poster.jpg`` is prunable instead of being kept forever by a slot-only check)."""
    sourced: Dict[int, Dict[Any, set]] = {}
    for items in matched.values():
        for item in items:
            box_slots = (item.get("asset_ref") or {}).get("slots")
            slots = box_slots if box_slots else _slots_from_files(item.get("files") or [])
            provided: Dict[Any, set] = {}
            poster = slots.get(SLOT_POSTER)
            if poster and os.path.isfile(poster):
                provided.setdefault(SLOT_POSTER, set()).add(os.path.splitext(poster)[1].lower())
            for season, path in (slots.get("seasons") or {}).items():
                if path and os.path.isfile(path):
                    provided.setdefault(int(season), set()).add(os.path.splitext(path)[1].lower())
            if provided and item.get("media_ref") is not None:
                merged = sourced.setdefault(id(item["media_ref"]), {})
                for slot, exts in provided.items():
                    merged.setdefault(slot, set()).update(exts)
    return sourced


def pack_cards(items: List[Dict]) -> List[Dict]:
    """A drive's item list with its episode cards packed, so a big card library stays a small
    report: one entry per show, season and source folder, with the show's details once,
    `folder`, and `cards` = {"S01E01": file name}. Every other item stays as it is."""
    packed: List[Dict] = []
    packs: Dict[tuple, Dict] = {}
    for item in items:
        numbers = card_numbers(str(item.get("slot") or ""))
        if numbers is None or not item.get("file"):
            packed.append(item)
            continue
        folder, name = os.path.split(item["file"])
        key = (item["title"], item["year"], item["type"], item["tmdb_id"], item["tvdb_id"], item["imdb_id"], numbers[0], folder)
        pack = packs.get(key)
        if pack is None:
            pack = packs[key] = {**{k: v for k, v in item.items() if k not in ("slot", "file")}, "season": numbers[0], "folder": folder, "cards": {}}
            packed.append(pack)
        pack["cards"][item["slot"]] = name
    return packed


def build_artwork_drive_usage(db, artwork_renamed: Dict) -> Dict[str, Any]:
    """Per-artwork-drive usage stats from a rename's winner/loser tracking — bar counts plus
    the item lists behind the View modal. Mirrors the poster drive_usage keys; the winning
    entry for a destination doubles as the outranked item's metadata. Episode cards are counted
    one by one and listed packed (pack_cards)."""
    from models.artwork_drive import ArtworkDrive

    winning: Dict[str, tuple] = artwork_renamed.get("winning_files") or {}
    outranked_files = artwork_renamed.get("outranked_files") or []
    # Cards a season's winning drive has no card for: not placed, so they carry their own details.
    unplaced: Dict[str, tuple] = artwork_renamed.get("unplaced_files") or {}

    prefixes: List[tuple] = []
    for drive in db.query(ArtworkDrive).all():
        prefix = str(drive.get_local_path(validate=False)).rstrip(os.sep) + os.sep
        prefixes.append((prefix, drive))
    prefixes.sort(key=lambda entry: (-len(entry[0]), entry[0]))

    def _drive_of(path: str):
        for prefix, mapped in prefixes:
            if path.startswith(prefix):
                return mapped
        return None

    def _item(entry: tuple) -> Dict:
        src_file, title, year, tmdb_type, slot, tmdb_id, tvdb_id, imdb_id, poster_url, available = entry
        return {
            "title": title,
            "year": year,
            "type": tmdb_type,
            "season": None,
            "slot": slot,
            "tmdb_id": tmdb_id,
            "tvdb_id": tvdb_id,
            "imdb_id": imdb_id,
            "poster_url": poster_url,
            "available": available,
            "file": str(src_file),
        }

    usage: Dict[str, Dict] = {}
    items: Dict[str, List[Dict]] = {}
    outranked_items: Dict[str, List[Dict]] = {}

    def _entry(drive) -> Dict:
        return usage.setdefault(drive.drive_id, {
            "drive_id": drive.drive_id,
            "name": drive.display_name or drive.name,
            "count": 0,
            "outranked": 0,
        })

    for dest_path, entry in winning.items():
        drive = _drive_of(str(entry[0]))
        if not drive:
            continue
        _entry(drive)["count"] += 1
        items.setdefault(drive.drive_id, []).append(_item(entry))

    # Same rules as the poster tally: once per destination per drive, never against a
    # destination the drive won itself.
    seen: set = set()
    for dest_path, src_file in outranked_files:
        drive = _drive_of(str(src_file))
        if not drive or (dest_path, drive.drive_id) in seen:
            continue
        win_entry = winning.get(dest_path)
        win_drive = _drive_of(str(win_entry[0])) if win_entry else None
        if win_drive and win_drive.drive_id == drive.drive_id:
            continue
        seen.add((dest_path, drive.drive_id))
        _entry(drive)["outranked"] += 1
        details = win_entry or unplaced.get(dest_path)
        if details:
            # The LOSER's own file — the preview should show what this drive offers.
            outranked_items.setdefault(drive.drive_id, []).append({**_item(details), "file": str(src_file)})

    return {
        "artwork_drive_usage": sorted(usage.values(), key=lambda u: (-u["count"], -u["outranked"])),
        "artwork_drive_items": {drive_id: pack_cards(listed) for drive_id, listed in items.items()},
        "artwork_drive_outranked": {drive_id: pack_cards(listed) for drive_id, listed in outranked_items.items()},
    }


def subscribed_priority_drives(db: Session) -> List[Any]:
    """The poster drives the renamer would use, in priority order. Raises ValueError when no
    priority list is configured or none of its drives are subscribed."""
    from models.drive import Drive

    setting = get_setting(db, "poster_drive_priority")
    if not setting or not setting.value:
        raise ValueError("No poster drive priority configured")
    try:
        drive_ids = json.loads(setting.value).get("drive_ids", [])
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid poster drive priority configuration: {exc}")
    drives = []
    for drive_id in drive_ids:
        drive = db.query(Drive).filter(Drive.id == drive_id, Drive.subscribed == True).first()
        if drive:
            drives.append(drive)
    if not drives:
        raise ValueError("No poster drives in the priority list are subscribed")
    return drives


def apply_poster_overrides(
    db,
    matched_assets: MediaDict,
    media_dict: Optional[MediaDict] = None,
    domains: Tuple[str, ...] = ("poster", "artwork"),
) -> int:
    """Swap matched boxes' slots to the user's chosen drive (Drive Usage 'Use' overrides)
    when that drive has a candidate for the slot — poster/seasons for poster-domain
    overrides, logo/background/square for artwork-domain ones. An artwork set also takes
    the drive's episode cards, a whole season at a time. The displaced winner joins
    slot_runners so stats keep counting it as outranked; a drive with no candidate leaves
    the slot on normal priority. Runs before anything derives from the match.

    An override naming one ``file`` (a poster/season, or a logo/background/square piece)
    drops that exact file into its slot whether or not any drive matched the item; with
    ``media_dict`` given, an item nothing matched gets a synthesized entry so the pick still
    places. ``domains`` limits which overrides apply (the artwork-only pass must never place
    a poster)."""
    from models.artwork_drive import ArtworkDrive
    from models.drive import Drive
    from models.poster_override import PosterOverride
    from util.posters.match import media_source_refs

    def _domain(ov) -> str:
        return getattr(ov, "domain", None) or "poster"

    art_slots = (SLOT_LOGO, SLOT_BACKGROUND, SLOT_SQUARE)
    overrides = [ov for ov in db.query(PosterOverride).all() if _domain(ov) in domains]
    if not overrides:
        return 0

    drives_by_prefix: List[tuple] = []
    names_by_id: Dict[str, str] = {}
    roots_by_domain: Dict[tuple, str] = {}  # (domain, drive_id) -> local root
    for drive in db.query(Drive).all():
        root = str(drive.get_local_path(validate=False)).rstrip(os.sep)
        drives_by_prefix.append((root + os.sep, drive.drive_id))
        names_by_id[drive.drive_id] = drive.display_name or drive.name
        roots_by_domain[("poster", drive.drive_id)] = root
    for drive in db.query(ArtworkDrive).all():
        root = str(drive.get_local_path(validate=False)).rstrip(os.sep)
        drives_by_prefix.append((root + os.sep, drive.drive_id))
        names_by_id[drive.drive_id] = drive.display_name or drive.name
        roots_by_domain[("artwork", drive.drive_id)] = root
    drives_by_prefix.sort(key=lambda entry: (-len(entry[0]), entry[0]))

    def _drive_id_of(path) -> Optional[str]:
        for prefix, drive_id in drives_by_prefix:
            if str(path).startswith(prefix):
                return drive_id
        return None

    def _file_of(ov) -> Optional[str]:
        """Absolute path of a file-level override, or None when the drive is gone."""
        root = roots_by_domain.get((_domain(ov), ov.drive_id))
        return os.path.join(root, ov.file) if root and ov.file else None

    by_tmdb: Dict[tuple, List] = {}
    by_title: Dict[tuple, List] = {}
    for ov in overrides:
        if ov.tmdb_id:
            by_tmdb.setdefault((ov.media_type, ov.tmdb_id), []).append(ov)
        by_title.setdefault((ov.media_type, (ov.title or "").strip().lower(), ov.year), []).append(ov)

    def _swap(current, candidates, ov_drive_id):
        pool = ([current] if current else []) + [c for c in candidates if c]
        chosen = next((p for p in pool if _drive_id_of(p) == ov_drive_id), None)
        if not chosen:
            return ("missing", None, None)
        if chosen == current:
            return ("redundant", None, None)
        return ("swapped", chosen, [p for p in pool if p != chosen])

    def _swap_file(current, candidates, chosen):
        # The exact file wins outright; it needn't be among the drives' matched candidates.
        if not chosen or not os.path.isfile(chosen):
            return ("missing", None, None)
        if chosen == current:
            return ("pinned", None, None)
        pool = ([current] if current else []) + [c for c in candidates if c]
        return ("swapped", chosen, [p for p in pool if p != chosen])

    def _swap_card_seasons(slots, runners, drive_id) -> int:
        """Hand the chosen drive every season of cards it offers; the cards it displaces
        become runners. Returns the seasons swapped."""
        episodes = slots.setdefault("episodes", {})
        card_runners = runners.setdefault("episodes", {})
        offered: Dict[str, Dict[str, str]] = {}
        for key, paths in card_runners.items():
            mine = next((p for p in paths if _drive_id_of(p) == drive_id), None)
            if mine:
                offered.setdefault(key.split("E", 1)[0], {})[key] = mine
        swapped = 0
        for season, cards in offered.items():
            held = [k for k in episodes if k.split("E", 1)[0] == season]
            if held and _drive_id_of(episodes[held[0]]) == drive_id:
                continue
            for key in held:
                card_runners.setdefault(key, []).append(episodes.pop(key))
            for key, path in cards.items():
                episodes[key] = path
                card_runners[key] = [p for p in card_runners[key] if p != path]
            swapped += 1
        return swapped

    def _media_has_season(media, season) -> bool:
        numbers = [s.get("season_number") for s in ((media or {}).get("seasons") or [])]
        return season in numbers if numbers else True

    _slot_labels = {SLOT_LOGO: "Logo", SLOT_BACKGROUND: "Background", SLOT_SQUARE: "Square"}

    def _card_season(slot) -> Optional[int]:
        """The season of an episode card's slot ('S01E01'), None for any other slot."""
        m = re.fullmatch(r"S(\d+)E\d+", str(slot or ""))
        return int(m.group(1)) if m else None

    def _item_label(item, season, art_slot=None) -> str:
        title = item.get("title") or "Unknown"
        name = f"{title} ({item['year']})" if item.get("year") else title
        if art_slot is not None:
            name += f" — {_slot_labels.get(art_slot, art_slot)}"
        elif season is not None:
            name += " — Specials" if season == 0 else f" — Season {season}"
        return name

    def _log_swap(item, season, ov, displaced_path, art_slot=None) -> None:
        name = _item_label(item, season, art_slot)
        chosen_name = names_by_id.get(ov.drive_id, ov.drive_id)
        displaced_id = _drive_id_of(displaced_path) if displaced_path else None
        displaced_name = (names_by_id.get(displaced_id, displaced_id) if displaced_id else None) or "no prior source"
        what = f"'{os.path.basename(ov.file)}'" if ov.file else ("artwork" if art_slot is not None else "poster")
        log_info(
            LogTags.RENAMER,
            f"  → Override: '{name}' uses [{chosen_name}]'s {what} instead of priority winner [{displaced_name}]",
            media=name, drive=chosen_name, displaced=displaced_name, source="override",
        )

    def _log_missing_file(ov) -> None:
        drive_name = names_by_id.get(ov.drive_id, ov.drive_id)
        log_warning(
            LogTags.RENAMER,
            f"  → Override file for '{ov.title}' is gone from [{drive_name}] ('{ov.file}') — back to normal priority",
            media=ov.title, drive=drive_name, file=ov.file, source="override",
        )

    applied = 0
    outcomes: Dict[int, Dict[str, int]] = {}  # ov.id -> counts per swap status

    def _mark(ov, status: str) -> None:
        counts = outcomes.setdefault(ov.id, {"swapped": 0, "redundant": 0, "missing": 0, "pinned": 0})
        counts[status] += 1

    def _overrides_for(media_type, tmdb_id, title, year):
        matches = by_tmdb.get((media_type, tmdb_id), []) if tmdb_id else []
        return matches or by_title.get((media_type, (title or "").strip().lower(), year), [])

    for asset_type, items in (matched_assets or {}).items():
        media_type = GROUP_TITLE_TYPES.get(asset_type, asset_type)
        for item in items:
            box = item.get("asset_ref") or {}
            slots = box.get("slots")
            if not slots:
                continue
            matches = _overrides_for(media_type, item.get("tmdb_id"), item.get("title"), item.get("year"))
            if not matches:
                continue
            runners = box.setdefault("slot_runners", {})
            season_runners = runners.setdefault("seasons", {})
            seasons = slots.get("seasons") or {}

            # set-scope first so a specific slot pick can still win over it.
            for ov in sorted(matches, key=lambda o: 0 if o.scope == "set" else 1):
                if _domain(ov) == "artwork":
                    if ov.scope == "set":
                        targets = [("art", s) for s in art_slots if slots.get(s)]
                        if asset_type == "shows":
                            targets.append(("cards", None))
                    elif ov.file and _card_season(ov.slot) is not None:
                        # One exact card for one episode of a show, when the show has that season.
                        targets = [("card", ov.slot)] if asset_type == "shows" and _media_has_season(item.get("media_ref"), _card_season(ov.slot)) else []
                    elif ov.file:
                        # A file pick may fill a piece no drive offered.
                        targets = [("art", ov.slot)] if ov.slot in art_slots else []
                    else:
                        targets = [("art", ov.slot)] if ov.slot in art_slots and slots.get(ov.slot) else []
                elif ov.scope == "set":
                    targets = [("poster", None)] + [("season", s) for s in seasons]
                elif ov.season is None:
                    targets = [("poster", None)]
                elif ov.file:
                    # A file pick may fill a season no drive matched, as long as the show has it.
                    targets = [("season", ov.season)] if _media_has_season(item.get("media_ref"), ov.season) else []
                else:
                    targets = [("season", ov.season)] if ov.season in seasons else []
                chosen_file = _file_of(ov) if ov.file else None

                def swap(cur, cands):
                    return _swap_file(cur, cands, chosen_file) if ov.file else _swap(cur, cands, ov.drive_id)
                for kind, key in targets:
                    if kind == "season":
                        displaced = seasons.get(key)
                        status, chosen, rest = swap(displaced, season_runners.get(key) or [])
                        _mark(ov, status)
                        if status == "swapped":
                            seasons[key], season_runners[key] = chosen, rest
                            applied += 1
                            _log_swap(item, key, ov, displaced)
                    elif kind == "cards":
                        swapped = _swap_card_seasons(slots, runners, ov.drive_id)
                        status = "swapped" if swapped else None
                        if swapped:
                            _mark(ov, status)
                            applied += swapped
                            log_info(
                                LogTags.RENAMER,
                                f"  → Override: '{_item_label(item, None)}' uses [{names_by_id.get(ov.drive_id, ov.drive_id)}]'s "
                                f"episode cards for {swapped} season(s)",
                                media=_item_label(item, None), drive=names_by_id.get(ov.drive_id, ov.drive_id), source="override",
                            )
                    elif kind == "card":
                        episodes = slots.setdefault("episodes", {})
                        card_runners = runners.setdefault("episodes", {})
                        displaced = episodes.get(key)
                        status, chosen, rest = swap(displaced, card_runners.get(key) or [])
                        _mark(ov, status)
                        if status == "swapped":
                            episodes[key], card_runners[key] = chosen, rest
                            applied += 1
                            _log_swap(item, None, ov, displaced, art_slot=key)
                    else:
                        slot_key = SLOT_POSTER if kind == "poster" else key
                        displaced = slots.get(slot_key)
                        status, chosen, rest = swap(displaced, runners.get(slot_key) or [])
                        _mark(ov, status)
                        if status == "swapped":
                            slots[slot_key], runners[slot_key] = chosen, rest
                            applied += 1
                            _log_swap(item, None, ov, displaced, art_slot=None if kind == "poster" else slot_key)
                    if status == "missing" and ov.file:
                        _log_missing_file(ov)

    # File picks for items no drive matched: give them an entry of their own so the pick places.
    if media_dict:
        matched_media_ids = {
            id(item["media_ref"])
            for items in (matched_assets or {}).values()
            for item in items
            if item.get("media_ref") is not None
        }
        for asset_type, media_type in GROUP_TITLE_TYPES.items():
            for media in media_dict.get(asset_type) or []:
                if id(media) in matched_media_ids:
                    continue
                # Series/collections keep their TMDB id on tmdb_id_ref (off the matcher).
                tmdb_id = media.get("tmdb_id") or media.get("tmdb_id_ref")
                picks = [
                    ov for ov in _overrides_for(media_type, tmdb_id, media.get("title"), media.get("year"))
                    if ov.file and ov.id not in outcomes
                ]
                if not picks:
                    continue
                if not media.get("folder"):
                    log_warning(
                        LogTags.RENAMER,
                        f"  → Override for '{media.get('title')}' skipped: the library item has no folder to place into",
                        media=media.get("title"), source="override",
                    )
                    continue
                poster = None
                season_files: Dict[int, str] = {}
                art_files: Dict[str, str] = {}
                card_files: Dict[str, str] = {}
                for ov in picks:
                    chosen_file = _file_of(ov)
                    if not chosen_file or not os.path.isfile(chosen_file):
                        _mark(ov, "missing")
                        _log_missing_file(ov)
                        continue
                    is_art = _domain(ov) == "artwork"
                    if is_art and _card_season(ov.slot) is not None:
                        if asset_type != "shows" or not _media_has_season(media, _card_season(ov.slot)):
                            continue
                        card_files[ov.slot] = chosen_file
                    elif is_art:
                        if ov.slot not in art_slots:
                            continue
                        art_files[ov.slot] = chosen_file
                    elif ov.season is None:
                        poster = chosen_file
                    elif _media_has_season(media, ov.season):
                        season_files[ov.season] = chosen_file
                    else:
                        continue
                    _mark(ov, "swapped")
                    applied += 1
                    _log_swap(media, ov.season, ov, None, art_slot=ov.slot if is_art else None)
                if not poster and not season_files and not art_files and not card_files:
                    continue
                box = {
                    "slots": build_slots(
                        poster=poster,
                        logo=art_files.get(SLOT_LOGO),
                        background=art_files.get(SLOT_BACKGROUND),
                        square=art_files.get(SLOT_SQUARE),
                        seasons=season_files,
                        episodes=card_files,
                    ),
                    "slot_runners": {},
                }
                entry = {
                    "title": media["title"],
                    "year": media.get("year"),
                    "folder": media.get("folder"),
                    "extra_folders": media.get("extra_folders") or [],
                    "files": ([poster] if poster else [])
                    + [season_files[n] for n in sorted(season_files)]
                    + [art_files[s] for s in art_slots if s in art_files],
                    "seasons_numbers": sorted(season_files) or None,
                    "asset_ref": box,
                    "media_ref": media,
                    "match_reason": "poster override",
                    **media_source_refs(media),
                }
                matched_assets.setdefault(asset_type, []).append(entry)
                matched_media_ids.add(id(media))

    # Prune drive pins that changed nothing (kept if any slot swapped or is missing).
    # A file pick is a deliberate choice and stays even while it already wins.
    removed = 0
    for ov in overrides:
        if ov.file:
            continue
        counts = outcomes.get(ov.id)
        if counts and counts["redundant"] > 0 and counts["swapped"] == 0 and counts["missing"] == 0:
            log_info(
                LogTags.RENAMER,
                f"  → Removed redundant override for '{ov.title}': [{names_by_id.get(ov.drive_id, ov.drive_id)}] already wins by priority",
                media=ov.title, drive=names_by_id.get(ov.drive_id, ov.drive_id), source="override",
            )
            db.delete(ov)
            removed += 1
    if removed:
        db.commit()

    if applied:
        log_info(LogTags.RENAMER, f"Applied {applied} poster override slot swap(s)", count=applied)
    return applied


def sourced_poster_slots_by_media(db: Session, media_dict: MediaDict) -> Dict[int, Dict[Any, set]]:
    """Standalone-cleanup half of the poster sourcing: scan the subscribed priority drives
    and match them to the live media, mirroring artwork's ``sourced_types_by_media``. Raises
    ValueError (no subscribed drives) / OSError (missing or empty drive folder) — expected
    failures callers degrade to 'prune nothing'; a defect propagates."""
    source_dirs = []
    for drive in subscribed_priority_drives(db):
        path = drive.get_local_path(validate=False)
        if not path.is_dir():
            raise OSError(f"Poster drive folder missing for '{drive.name}': {path}")
        source_dirs.append(str(path))
    assets_dict, prefix_index = get_assets_files(source_dirs)
    if not assets_dict:
        raise OSError("Poster drive scan found no assets (empty or unreadable drive folders)")
    matched = match_assets_to_media(
        media_dict, prefix_index, strict_folder_match=False,
        label="poster drive sources", report_near_misses=False,
    )
    # Same override swaps the rename applies — keeps place/prune extension parity.
    apply_poster_overrides(db, matched, media_dict)
    return sourced_poster_slots_from_matched(matched)


def _tmdb_language(language: Any) -> str:
    """The language to ask TMDB for a library's collections in: '' for an English library and
    for one whose server names no language, since TMDB answers in English by itself."""
    code = str(language or "").strip().replace("_", "-")  # TMDB reads "de_DE" as no language at all
    return "" if code.lower().split("-")[0] in ("", "en") else code


def _add_collection_titles(collection: Dict[str, Any], name: str) -> None:
    """Add another name of a collection, and that name's own variants, to its other titles."""
    name = unidecode(html.unescape(name))
    titles = collection.setdefault("alternate_titles", [])
    normalized = collection.setdefault("normalized_alternate_titles", [])
    for title in [name, *generate_title_variants(name)["alternate_titles"]]:
        if title not in titles:
            titles.append(title)
        if normalize_titles(title) not in normalized:
            normalized.append(normalize_titles(title))


def _movie_tmdb_ids(items: List[Any]) -> Set[int]:
    """The TMDB ids of the movies among a collection's members."""
    return {
        int(item.provider_ids["tmdb"]) for item in items
        if item.item_type == "movie" and str(item.provider_ids.get("tmdb") or "").isdigit()
    }


class _NoAnswer(Exception):
    """TMDB or a server did not answer, so a collection's lookup is asked again on the next run."""


class AssetRenamerService:
    """Service for renaming posters to Plex-compatible format."""

    def __init__(self, db: Session) -> None:
        self.db = db
        self.logger = logger
        self._media_fetch_failed_types: set[str] = set()
        # A run's collection requests in a row that TMDB did not answer
        self._tmdb_failed_in_a_row = 0
        # (instance, normalized title) -> asks the collection's server for its movies' TMDB ids
        self._collection_movies: Dict[Tuple[str, str], Callable[[], Set[int]]] = {}

    @property
    def media_fetch_failed_types(self) -> set[str]:
        """Media types ("movies"/"shows"/"collections") whose media-server or arr fetch failed
        in the last get_media_from_instances call; cleanup treats them as unsafe to prune."""
        return set(self._media_fetch_failed_types)

    def _asset_matches_target(
        self,
        asset: Dict[str, Any],
        *,
        target_media_type: Optional[str],
        target_title_keys: set[str],
        target_year: Optional[int],
        target_tmdb_id: Optional[int],
        target_tvdb_id: Optional[int],
        target_imdb_id: Optional[str],
        target_season_number: Optional[int],
    ) -> bool:
        # An artwork item names no type and goes with either, as it does for the matcher
        asset_type = str(asset.get("type") or "").strip().lower()

        if asset_type and target_media_type == "movie" and asset_type != "movies":
            return False
        if asset_type and target_media_type == "show" and asset_type != "shows":
            return False

        asset_tmdb_raw = asset.get("tmdb_id")
        asset_tvdb_raw = asset.get("tvdb_id")
        asset_imdb_raw = asset.get("imdb_id")
        try:
            asset_tmdb: Optional[int] = int(asset_tmdb_raw) if asset_tmdb_raw is not None else None
        except (ValueError, TypeError):
            asset_tmdb = None
        try:
            asset_tvdb: Optional[int] = int(asset_tvdb_raw) if asset_tvdb_raw is not None else None
        except (ValueError, TypeError):
            asset_tvdb = None
        asset_imdb = str(asset_imdb_raw).strip().lower() if asset_imdb_raw else None

        if target_tmdb_id is not None and asset_tmdb == target_tmdb_id:
            if target_media_type != "show":
                return True
        if target_tvdb_id is not None and asset_tvdb == target_tvdb_id:
            return True
        if target_imdb_id and asset_imdb and asset_imdb == target_imdb_id:
            return True

        # When a specific year is requested and the asset also has a year, require they match.
        # This prevents "3:10 to Yuma (2007)" assets from passing a filter for year=1957
        # when normalize_titles strips years from both sides and can't distinguish them.
        # ID-based early returns above are exempt since IDs already uniquely identify the item.
        asset_year = asset.get("year")
        if target_year is not None and asset_year is not None and asset_year != target_year:
            return False

        normalized_title = str(asset.get("normalized_title") or "").strip().lower()
        if not normalized_title:
            normalized_title = normalize_titles(str(asset.get("title") or ""))

        if target_title_keys and normalized_title not in target_title_keys:
            normalized_alternates = asset.get("normalized_alternate_titles")
            if isinstance(normalized_alternates, list):
                alternate_keys = {
                    str(value).strip().lower()
                    for value in normalized_alternates
                    if isinstance(value, str) and value.strip()
                }
                if not (alternate_keys & target_title_keys):
                    return False
            else:
                return False

        if target_media_type == "show" and target_season_number is not None:
            season_numbers = asset.get("season_numbers")
            if isinstance(season_numbers, list) and season_numbers:
                if target_season_number not in {int(number) for number in season_numbers if isinstance(number, int)}:
                    return False

        return True

    @staticmethod
    def _target_title_keys_and_imdb(target_title: Optional[str], target_year: Optional[int],
                                    target_imdb_id: Optional[str]) -> Tuple[set[str], Optional[str]]:
        """The title forms and the imdb id a target is compared by."""
        title_keys: set[str] = set()
        if target_title:
            title_keys.add(normalize_titles(target_title))
            if target_year is not None:
                title_keys.add(normalize_titles(f"{target_title} ({target_year})"))
        normalized_imdb = target_imdb_id.strip().lower() if isinstance(target_imdb_id, str) and target_imdb_id.strip() else None
        return title_keys, normalized_imdb

    def _may_end_in_target(self, *, target_title: Optional[str], target_year: Optional[int], target_tmdb_id: Optional[int],
                           target_tvdb_id: Optional[int], target_imdb_id: Optional[str]) -> Optional[Callable[[Dict[str, Any]], bool]]:
        """A test for one scanned box: does it carry an id or a title the target is found by? A merged
        group the target filter keeps always holds such a box. None without a target title: then
        the filter keeps groups by type alone and no box can be left out."""
        title_keys, normalized_imdb = self._target_title_keys_and_imdb(target_title, target_year, target_imdb_id)
        if not title_keys:
            return None
        return lambda box: self._asset_matches_target(
            box, target_media_type=None, target_title_keys=title_keys, target_year=None, target_tmdb_id=target_tmdb_id,
            target_tvdb_id=target_tvdb_id, target_imdb_id=normalized_imdb, target_season_number=None)

    def _filter_assets_for_target(
        self,
        assets_dict: List[Dict[str, Any]],
        *,
        target_media_type: Optional[str],
        target_title: Optional[str],
        target_year: Optional[int],
        target_tmdb_id: Optional[int],
        target_tvdb_id: Optional[int],
        target_imdb_id: Optional[str],
        target_season_number: Optional[int],
    ) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
        title_keys, normalized_imdb = self._target_title_keys_and_imdb(target_title, target_year, target_imdb_id)

        filtered_assets = [
            asset
            for asset in assets_dict
            if self._asset_matches_target(
                asset,
                target_media_type=target_media_type,
                target_title_keys=title_keys,
                target_year=target_year,
                target_tmdb_id=target_tmdb_id,
                target_tvdb_id=target_tvdb_id,
                target_imdb_id=normalized_imdb,
                target_season_number=target_season_number,
            )
        ]

        filtered_index = create_new_empty_index()
        for asset in filtered_assets:
            build_search_index(filtered_index, str(asset.get("title", "")), asset)

        return filtered_assets, filtered_index

    def _connect_media_server(self, instance: Dict[str, Any], log_tag: str, purpose: str) -> Optional[Any]:
        """Connect to a media server instance, logging the attempt; None (logged) on failure."""
        # Resolved at call time so tests can monkeypatch util.media_server's factory
        from util.media_server import create_media_server_client

        server_label = instance_label(instance)
        log_info(log_tag, f"Connecting to {server_label} at {instance.get('url')} to fetch {purpose}...")
        client = create_media_server_client(instance)
        if client is None:
            log_error(log_tag, f"Error connecting to {server_label}: connection failed")
        return client

    def _collections_unanswered(self, instance: Dict[str, Any], log_tag: str) -> None:
        """A server that is set up did not answer for its collections: they are unknown, not
        gone, so collection folders are kept this run. An empty server card is no server."""
        if not str(instance.get("url") or "").strip() or not str(instance.get("api_key") or "").strip():
            return
        self._media_fetch_failed_types.add("collections")
        log_warning(log_tag, f"{instance_label(instance)} did not answer for its collections; collection folders are protected from cleanup this run")

    def _fetch_media_server_collections(
        self,
        instance: Dict[str, Any],
        media_dict: MediaDict,
        log_tag: str = LogTags.RENAMER,
        selected_libraries: Optional[List[str]] = None,
        client: Optional[Any] = None,
    ) -> None:
        """
        Fetch collections from a media server instance (Plex sections or Jellyfin box sets).

        Args:
            instance: Instance config dict (name, url, api_key, optional type)
            media_dict: Dictionary to append collections to
            log_tag: Tag to use for logging (LogTags constant)
            selected_libraries: List of library keys to include (format: "instance_name:library_key")
            client: Already-connected client to reuse (None = connect here)
        """
        instance_name = str(instance.get("name") or "Plex")
        try:
            server_label = instance_label(instance)
            if client is None:
                client = self._connect_media_server(instance, log_tag, "collections")
                if client is None:
                    self._collections_unanswered(instance, log_tag)
                    return
            given_up = getattr(client, "failed_requests", 0)  # a listing a client gave up on comes back empty

            def add_collection(collection, library_title: Optional[str], library_type: str, language: str) -> None:
                if collection.smart:
                    log_debug(log_tag, f"Including smart collection: {collection.title}")

                server_title = html.unescape(collection.title)
                title = unidecode(server_title)
                normalized_title = normalize_titles(title)
                own_tmdb_id = str(collection.provider_ids.get("tmdb") or "")

                # Generate alternate title variants (like DAPS does)
                title_variants = generate_title_variants(title)

                # Pre-sanitize folder name to remove illegal chars (matches DAPS behavior)
                folder = illegal_chars_regex.sub("", title)

                listed_under = f"{instance_name} ({library_title})" if library_title else instance_name
                # Asked only when TMDB holds more than one collection under this one's name
                self._collection_movies.setdefault(
                    (listed_under, normalized_title), lambda: _movie_tmdb_ids(client.get_collection_items(collection))
                )

                media_dict["collections"].append({
                    "type": "collections",
                    "title": title,
                    "year": None,
                    "added": collection.added_at,
                    "folder": folder,  # Use pre-sanitized folder name
                    "normalized_title": normalized_title,
                    "alternate_titles": title_variants["alternate_titles"],
                    "normalized_alternate_titles": title_variants["normalized_alternate_titles"],
                    "instance": listed_under,
                    "library_type": library_type,  # 'movie' or 'show'
                    # For the TMDB lookup: the name as the server writes it, in the language its library is in
                    "server_title": server_title,
                    "language": language,
                    # Jellyfin and Tofa name the TMDB collection themselves; Plex does not
                    **({"tmdb_id_ref": int(own_tmdb_id)} if own_tmdb_id.isdigit() and int(own_tmdb_id) > 0 else {}),
                })

            if client.supports(CAP_PER_LIBRARY_COLLECTIONS):
                for library in client.get_libraries():
                    if library.type in LIBRARY_TYPES:
                        # Check if this library is selected
                        library_key = f"{instance_name}:{library.key}"
                        if selected_libraries is not None and library_key not in selected_libraries:
                            log_debug(log_tag, f"Skipping library '{library.title}' (not selected)")
                            continue

                        log_info(log_tag, f"Fetching collections from {server_label} library: {library.title}")
                        collections = client.get_collections(library.key)
                        language = client.library_language(library.key)
                        for collection in collections:
                            add_collection(collection, library.title, library.type, language)

                        log_info(log_tag, f"Found {len(collections)} collections in '{library.title}' ({server_label})")
            else:
                # Server-global collections (Jellyfin box sets): fetch once per instance.
                # Included when any of the instance's libraries is selected for this run.
                if selected_libraries is not None and not any(
                    str(key).startswith(f"{instance_name}:") for key in selected_libraries
                ):
                    log_debug(log_tag, f"Skipping collections for {server_label} (no libraries selected)")
                    return

                collections = client.get_collections()
                for collection in collections:
                    # Box sets aren't library-scoped; keyed as movie to match the
                    # yearless/token-less collection poster folder convention
                    add_collection(collection, None, "movie", client.library_language(collection.library_key) if collection.library_key else "")

                log_info(log_tag, f"Found {len(collections)} collections on {server_label}")

            if getattr(client, "failed_requests", 0) > given_up:
                self._collections_unanswered(instance, log_tag)

        except Exception as e:
            log_error(log_tag, f"Error connecting to {instance_name}: {e}")
            self._collections_unanswered(instance, log_tag)

    @staticmethod
    def _media_server_folder_candidates(item: Any, media_type: str) -> List[Tuple[str, str, Optional[str]]]:
        """Ordered distinct (folder basename, parent path, root path) per item path.
        Movies carry media file paths, shows directory paths; splits on / and \\ (server
        may be Windows). A multi-version item can span several folders — all are kept."""
        depth = 2 if media_type == "movies" else 1
        candidates: List[Tuple[str, str, Optional[str]]] = []
        seen: set = set()
        for raw in (item.paths or []):
            raw = str(raw)
            parts = [p for p in re.split(r"[\\/]+", raw) if p]
            if len(parts) < depth:
                continue
            folder = parts[-depth]
            sep = "\\" if "\\" in raw else "/"
            parent = sep.join(parts[:-(depth - 1)]) if depth > 1 else raw
            root = sep.join(parts[:-depth])
            if raw.startswith("/"):
                parent = "/" + parent if not parent.startswith("/") else parent
                root = "/" + root if root else ""
            key = parent.replace("\\", "/").rstrip("/").casefold()
            if not parent or key in seen:
                continue
            seen.add(key)
            candidates.append((folder, parent, root or None))
        return candidates

    def _fetch_media_server_media(
        self,
        instance: Dict[str, Any],
        media_dict: MediaDict,
        log_tag: str = LogTags.RENAMER,
        selected_libraries: Optional[List[str]] = None,
        client: Optional[Any] = None,
        media_types: Optional[List[str]] = None,
    ) -> None:
        """
        Fetch movies/shows from a media server instance (Plex or Jellyfin) as arr-shaped
        items, so users without Radarr/Sonarr can run the matching pipeline.

        Args:
            instance: Instance config dict (name, url, api_key, optional type)
            media_dict: Dictionary to append movies/series to
            log_tag: Tag to use for logging (LogTags constant)
            selected_libraries: List of library keys to include (format: "instance_name:library_key")
            client: Already-connected client to reuse (None = connect here)
            media_types: Only fetch these types ("movies"/"shows"); None = both
        """
        instance_name = str(instance.get("name") or "Plex")
        try:
            server_label = instance_label(instance)
            source = instance_type(instance)
            if client is None:
                client = self._connect_media_server(instance, log_tag, "movies/shows")
                if client is None:
                    self._media_fetch_failed_types.update(LIBRARY_GROUPS)
                    return

            for library in client.get_libraries():
                if library.type not in LIBRARY_TYPES:
                    continue
                library_key = f"{instance_name}:{library.key}"
                if selected_libraries is not None and library_key not in selected_libraries:
                    log_debug(log_tag, f"Skipping library '{library.title}' (not selected)")
                    continue
                media_type = "movies" if library.type == "movie" else "shows"
                if media_types is not None and media_type not in media_types:
                    continue
                try:
                    count = self._add_media_server_library(
                        client, library, media_type, media_dict, instance_name, source, log_tag
                    )
                    log_info(log_tag, f"Found {count} {media_type} in '{library.title}' ({server_label})")
                except Exception as e:
                    self._media_fetch_failed_types.add(media_type)
                    log_error(log_tag, f"Error fetching {media_type} from {server_label} library '{library.title}': {e}")

        except Exception as e:
            self._media_fetch_failed_types.update(LIBRARY_GROUPS)
            log_error(log_tag, f"Error connecting to {instance_name}: {e}")

    def _add_media_server_library(
        self,
        client: Any,
        library: Any,
        media_type: str,
        media_dict: MediaDict,
        instance_name: str,
        source: str,
        log_tag: str,
    ) -> int:
        def pid_int(ids: Dict[str, str], key: str) -> Optional[int]:
            v = str(ids.get(key) or "").strip()
            return int(v) if v.isdigit() else None

        items = client.get_library_items(
            library.key, item_types=["Movie"] if media_type == "movies" else ["Series"]
        )
        items = [i for i in items if i.item_type in LIBRARY_TYPES]

        seasons_by_show: Dict[str, List[Dict[str, Any]]] = {}
        if media_type == "shows":
            for season in client.get_library_seasons(library.key):
                if season.parent_id is None or season.index is None:
                    continue
                if season.child_count is not None and season.child_count <= 0:
                    continue
                # A virtual season (Jellyfin "display missing episodes") has a child count but no
                # files; carry it like a Sonarr unaired season, listed but not expecting a poster.
                seasons_by_show.setdefault(season.parent_id, []).append(
                    {"season_number": season.index, "season_has_episodes": not season.virtual, "monitored": True}
                )

        # Flat movie layouts: the parent dir is the library root, never a folder name.
        # Items sharing a proper movie folder (split editions) keep the real name.
        def norm_path(p: str) -> str:
            return re.sub(r"[\\/]+$", "", str(p)).replace("\\", "/").casefold()

        library_roots = {norm_path(loc) for loc in (getattr(library, "locations", None) or []) if loc}

        count = 0
        idless: List[Any] = []
        for item in items:
            title = unidecode(html.unescape(item.title))
            if not title:
                continue
            title_variants = generate_title_variants(title)
            # The agent's original title (Plex shows 'Seven', original 'Se7en') is a name a
            # placed folder or poster may carry, so lookups get it as an alternate.
            original = unidecode(html.unescape(item.original_title or "")).strip() if item.original_title else ""
            if original and normalize_titles(original) != normalize_titles(title) \
                    and original not in title_variants["alternate_titles"]:
                title_variants["alternate_titles"].append(original)
                title_variants["normalized_alternate_titles"].append(normalize_titles(original))
            candidates = self._media_server_folder_candidates(item, media_type)
            flat_roots = [c for c in candidates if media_type == "movies" and norm_path(c[1]) in library_roots]
            candidates = [c for c in candidates if c not in flat_roots]
            folder, parent, root = candidates[0] if candidates else (None, None, None)
            if not folder and flat_roots:
                root = flat_roots[0][1]
            extra_folders = list(dict.fromkeys(c[0] for c in candidates[1:] if c[0] and c[0] != folder))
            if not folder:
                base = f"{title} ({item.year})" if item.year else title
                folder = illegal_chars_regex.sub("", base)

            ids = item.provider_ids or {}
            entry: MediaItem = {
                "type": media_type,
                "title": title,
                "year": item.year,
                "folder": folder,
                "root_folder": root,
                "imdb_id": str(ids.get("imdb") or "").strip() or None,
                "added": item.added_at,
                "release_date": item.release_date,
                "poster_url": None,
                "monitored": True,
                "normalized_title": normalize_titles(title),
                "alternate_titles": title_variants["alternate_titles"],
                "normalized_alternate_titles": title_variants["normalized_alternate_titles"],
                "instance": f"{instance_name} ({library.title})",
                "source": source,
            }
            if item.thumb_path:
                # Local proxy preview only (poster_url stays None — nothing publishable)
                entry["thumb_url"] = thumb_proxy_url(instance_name, item.thumb_path)
            if extra_folders:
                entry["extra_folders"] = extra_folders
            if media_type == "movies":
                entry["tmdb_id"] = pid_int(ids, "tmdb")
                entry["status"] = "released"
                entry["has_file"] = True
            else:
                seasons = sorted(
                    seasons_by_show.get(item.item_id, []), key=lambda s: s["season_number"]
                )
                entry["tvdb_id"] = pid_int(ids, "tvdb")
                # Same convention as Sonarr items: the matcher stays on TVDB for series
                entry["tmdb_id_ref"] = pid_int(ids, "tmdb")
                entry["seasons"] = seasons
                entry["status"] = "continuing"
                entry["has_episodes"] = bool(seasons)
            media_dict[media_type].append(entry)
            count += 1
            if not any(entry.get(k) for k in (*ID_FIELDS, "tmdb_id_ref")):
                idless.append(item)
        if idless:
            log_warning(
                log_tag,
                f"{len(idless)} of {count} {media_type} in '{library.title}' ({instance_name}) carry no TMDB/TVDB/IMDb id "
                "— they can only merge with other sources and match posters by title and year",
                instance=instance_name, library=str(library.title), no_ids=len(idless), items=count,
            )
            for index, item in enumerate(idless):
                log = log_warning if index < IDLESS_DETAIL_LIMIT else log_debug
                log(log_tag, f"    {idless_item_label(item)}", media_title=item.title)
            if len(idless) > IDLESS_DETAIL_LIMIT:
                log_warning(
                    log_tag,
                    f"    ... and {len(idless) - IDLESS_DETAIL_LIMIT} more (enable debug logging for the full list)",
                )
        return count

    @staticmethod
    def _merge_folder_names(existing: MediaItem, duplicate: MediaItem) -> None:
        """Union duplicate copies' destination folder names into extra_folders, so each
        copy's on-disk folder gets its own asset folder (Kometa matches by folder name)."""
        def names(d: MediaItem) -> List[str]:
            base = os.path.basename(str(d.get("folder") or "").rstrip("/"))
            return [n for n in [base, *(d.get("extra_folders") or [])] if n]

        known = set(names(existing))
        for name in names(duplicate):
            if name not in known:
                existing.setdefault("extra_folders", []).append(name)
                known.add(name)

    @staticmethod
    def _note_unmergeable_twin(by_title_year: Dict[str, MediaItem], entry: MediaItem, log_tag: str) -> None:
        """Same title and year as an entry already kept, but one side has no id to merge on:
        say so, since the pair otherwise shows up as a silent duplicate."""
        key = f"{normalize_titles(str(entry.get('title') or ''))}_{entry.get('year')}"
        twin = by_title_year.get(key)
        if twin is None:
            by_title_year[key] = entry
            return

        def has_ids(item: MediaItem) -> bool:
            return any(item.get(k) for k in (*ID_FIELDS, "tmdb_id_ref"))

        if has_ids(twin) != has_ids(entry):
            idless, keyed = (entry, twin) if not has_ids(entry) else (twin, entry)
            log_warning(
                log_tag,
                f"Kept '{entry.get('title')} ({entry.get('year')})' from {idless.get('instance')} as a separate item: "
                f"it carries no TMDB/TVDB/IMDb id, so it can't merge with the {keyed.get('instance')} entry",
                title=entry.get("title"), year=entry.get("year"),
                idless_instance=idless.get("instance"), keyed_instance=keyed.get("instance"),
            )

    def _merge_duplicate_series(self, series_list: List[MediaItem], log_tag: str = LogTags.RENAMER) -> List[MediaItem]:
        """
        Merge duplicate series entries from multiple sources (Sonarr instances and media server libraries).
        Combines season lists to include all seasons across all instances (DAPS behavior).
        
        Args:
            series_list: List of series from all Sonarr instances
            log_tag: Tag to use for logging (LogTags constant)
            
        Returns:
            Deduplicated list with merged season data
        """
        if not series_list:
            return []
        
        # Group series by unique identifier (tvdb_id preferred, fallback to title+year)
        series_map: Dict[str, Dict[str, Any]] = {}
        merged_sources: set = set()
        by_title_year: Dict[str, Dict[str, Any]] = {}

        for series in series_list:
            # Create unique key - prefer TVDB ID, fallback to title+year
            tvdb_id = series.get("tvdb_id")
            if tvdb_id:
                key = f"tvdb_{tvdb_id}"
            else:
                title = series.get("title", "").lower()
                year = series.get("year", "")
                key = f"{title}_{year}"
            
            if key in series_map:
                # Merge with existing entry
                existing = series_map[key]
                
                # Merge season lists (union of all seasons)
                existing_seasons = existing.get("seasons", [])
                new_seasons = series.get("seasons", [])
                
                # Create dict to deduplicate by season_number
                season_dict = {s["season_number"]: s for s in existing_seasons}
                for season in new_seasons:
                    season_num = season["season_number"]
                    if season_num not in season_dict:
                        season_dict[season_num] = season
                
                existing["seasons"] = sorted(season_dict.values(), key=lambda s: s["season_number"])

                self._merge_folder_names(existing, series)

                # Combine instance names
                existing_instance = existing.get("instance", "")
                new_instance = series.get("instance", "")
                merged_sources.update(part for part in existing_instance.split(" & ") + [new_instance] if part)
                if new_instance and new_instance not in existing_instance:
                    existing["instance"] = f"{existing_instance} & {new_instance}"
                
                log_debug(
                    log_tag,
                    f"Merged '{series.get('title')}' from {new_instance} "
                    f"with {len(new_seasons)} seasons. Total unique seasons: {len(existing['seasons'])}"
                )
            else:
                # First time seeing this series
                series_map[key] = series
                self._note_unmergeable_twin(by_title_year, series, log_tag)

        merged_list = list(series_map.values())
        
        if len(merged_list) < len(series_list):
            sources_text = ", ".join(sorted(merged_sources)) or "multiple sources"
            log_info(
                log_tag,
                f"Deduplicated series: {len(series_list)} entries → {len(merged_list)} unique series "
                f"(merged {len(series_list) - len(merged_list)} duplicates from {sources_text})"
            )
        
        return merged_list

    def _merge_duplicate_movies(self, movies_list: List[MediaItem], log_tag: str = LogTags.RENAMER) -> List[MediaItem]:
        """
        Merge duplicate movie entries from multiple sources (Radarr instances and media server libraries).
        
        Args:
            movies_list: List of movies from all Radarr instances
            log_tag: Tag to use for logging (LogTags constant)
            
        Returns:
            Deduplicated list
        """
        if not movies_list:
            return []
        
        # Group movies by unique identifier (tmdb_id preferred, fallback to title+year)
        movies_map: Dict[str, Dict[str, Any]] = {}
        merged_sources: set = set()
        by_title_year: Dict[str, Dict[str, Any]] = {}

        for movie in movies_list:
            # Create unique key - prefer TMDB ID, fallback to title+year
            tmdb_id = movie.get("tmdb_id")
            if tmdb_id:
                key = f"tmdb_{tmdb_id}"
            else:
                title = movie.get("title", "").lower()
                year = movie.get("year", "")
                key = f"{title}_{year}"
            
            if key in movies_map:
                # Already exists - combine instance names and folder names
                existing = movies_map[key]
                self._merge_folder_names(existing, movie)
                existing_instance = existing.get("instance", "")
                new_instance = movie.get("instance", "")
                merged_sources.update(part for part in existing_instance.split(" & ") + [new_instance] if part)
                if new_instance and new_instance not in existing_instance:
                    existing["instance"] = f"{existing_instance} & {new_instance}"
                
                log_debug(
                    log_tag,
                    f"Merged '{movie.get('title')}' from {new_instance}"
                )
            else:
                # First time seeing this movie
                movies_map[key] = movie
                self._note_unmergeable_twin(by_title_year, movie, log_tag)

        merged_list = list(movies_map.values())
        
        if len(merged_list) < len(movies_list):
            sources_text = ", ".join(sorted(merged_sources)) or "multiple sources"
            log_info(
                log_tag,
                f"Deduplicated movies: {len(movies_list)} entries → {len(merged_list)} unique movies "
                f"(merged {len(movies_list) - len(merged_list)} duplicates from {sources_text})"
            )
        
        return merged_list

    def _merge_duplicate_collections(self, collections_list: List[MediaItem], log_tag: str = LogTags.RENAMER) -> List[MediaItem]:
        """
        Deduplicate collection entries from multiple Plex libraries.

        The same collection (e.g. 'Netflix Top 10') can appear in both a Movies
        and a TV library, producing identical destination folders.  Keep only the
        first-seen entry per normalized title so downstream matching doesn't try
        to write the same poster.jpg twice.

        Args:
            collections_list: List of collections from all Plex instances/libraries.
            log_tag: Tag to use for logging.

        Returns:
            Deduplicated list.
        """
        if not collections_list:
            return []

        seen: Dict[str, Dict[str, Any]] = {}
        for collection in collections_list:
            # Prefer TMDB ID as key; fall back to normalized title for custom collections
            tmdb_id = collection.get("tmdb_id")
            key = f"tmdb_{tmdb_id}" if tmdb_id else normalize_titles(collection.get("title", ""))
            if key not in seen:
                seen[key] = collection
            else:
                log_debug(
                    log_tag,
                    f"Deduplicated collection: '{collection.get('title')}' "
                    f"(instance: {collection.get('instance', '?')})"
                )

        merged_list = list(seen.values())
        if len(merged_list) < len(collections_list):
            log_info(
                log_tag,
                f"Deduplicated collections: {len(collections_list)} entries → {len(merged_list)} unique "
                f"(removed {len(collections_list) - len(merged_list)} duplicates across media server libraries)"
            )

        return merged_list

    def process_file(
        self, file: str, new_file_path: str, action_type: str
    ) -> None:
        """
        Perform a file operation (copy, move, hardlink, or symlink) between paths.
        
        Args:
            file: Original file path.
            new_file_path: Destination file path.
            action_type: Operation type: 'copy', 'move', 'hardlink', or 'symlink'.
        """
        try:
            if action_type == "copy":
                # copy2 preserves mtime so filecmp shallow stat-check short-circuits on re-runs.
                shutil.copy2(file, new_file_path)
                # Drop source from page cache — won't be needed again this run.
                try:
                    with open(file, "rb") as f:
                        os.posix_fadvise(f.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
                except (AttributeError, OSError, Exception):
                    pass
            elif action_type == "move":
                shutil.move(file, new_file_path)
            elif action_type == "hardlink":
                os.link(file, new_file_path)
            elif action_type == "symlink":
                os.symlink(file, new_file_path)
        except OSError as e:
            log_error(LogTags.RENAMER, f"Error {action_type}ing file: {e}")

    def rename_files(
        self,
        matched_assets: MediaDict,
        destination_dir: str,
        action_type: str = "copy",
        asset_folders: bool = True,
        dry_run: bool = False,
        progress_callback: Optional[RenameProgressCallback] = None,
        artwork_destination: Optional[str] = None,
        artwork_slot_filter: Optional[set] = None,
    ) -> Tuple[MediaDict, List[str], List[str], Dict[str, tuple], Dict[str, Any]]:
        """
        Rename matched assets to Plex-compatible filenames and handle folder structure.
        
        Args:
            matched_assets: Dictionary of matched poster assets.
            destination_dir: Destination directory for renamed posters.
            action_type: File operation type ('copy', 'move', 'hardlink', 'symlink').
            asset_folders: Whether to create asset folders.
            dry_run: If True, simulate without making changes.
            progress_callback: Optional callback function(current, total, item_name) for progress updates.
            
        Returns:
            Tuple of (output dict, destination files copied/updated, source files processed,
            winning_source_files mapping dest_path -> (source_file_path, title, year,
            tmdb_type, season, tmdb_id, tvdb_id, imdb_id, poster_url),
            outranked_source_files list of (dest_path, source_file), artwork_renamed).
        """
        output: MediaDict = {}
        renamed_files = []  # Destination files that were copied/updated
        # Of those, which were artwork — broken down the same way posters are (by media type),
        # plus by artwork type, so the summary can show more than a bare total.
        artwork_renamed: Dict[str, Any] = {
            "total": 0,
            "by_media": {group: 0 for group in MEDIA_GROUPS},
            "by_type": {"logo": 0, "background": 0, "squareart": 0, "card": 0},
            # Winner/loser tracking for the artwork drive-usage report, same shapes as the
            # poster winning_source_files / outranked_source_files (season slot holds the
            # artwork slot name instead).
            "winning_files": {},   # dest_path -> (source_file, title, year, type, slot, ids...)
            "outranked_files": [],  # (dest_path, source_file)
            "unplaced_files": {},  # dest_path -> the same details, for an outranked card nothing was placed at
        }

        def _tally_artwork(media_type: str, slot: str) -> None:
            artwork_renamed["total"] += 1
            if media_type in artwork_renamed["by_media"]:
                artwork_renamed["by_media"][media_type] += 1
            # On disk the square slot is 'square'; the internal artwork type is 'squareart'.
            slot_key = "squareart" if slot == SLOT_SQUARE else "card" if slot == SLOT_EPISODE else slot
            if slot_key in artwork_renamed["by_type"]:
                artwork_renamed["by_type"][slot_key] += 1
        processed_source_files = []  # Source files that were checked (copied or skipped if identical)
        # dest_path -> (source_file_path, title, year, tmdb_type, season_num)
        winning_source_files: Dict[str, tuple] = {}
        outranked_source_files: List[tuple] = []  # (dest_path, source_file) — matched but a higher-priority source won
        
        asset_types: List[str] = ["collections", "movies", "shows"]
        log_info(LogTags.RENAMER, "Renaming assets, please wait...")

        # Artwork with no poster needs no special case: an artwork box lives in the same asset
        # index, so an item whose only source is artwork simply matches as itself.

        # Calculate total items to process
        total_items = sum(len(matched_assets[asset_type]) for asset_type in asset_types)
        current_item = 0
        written_dest_paths: Dict[str, str] = {}  # dest_path -> source filename that won
        
        for asset_type in asset_types:
            output[asset_type] = []
            if matched_assets[asset_type]:
                for item in matched_assets[asset_type]:
                    current_item += 1

                    item_name = f"{item.get('title', 'Unknown')} ({item.get('year', 'N/A')})"
                    item_had_changes = False
                    
                    messages: List[str] = []
                    files = item["files"]
                    folder = item["folder"]
                    
                    # Extract only the folder name (not full path) from media library path
                    if folder:
                        folder = os.path.basename(folder.rstrip("/"))
                    
                    # Sanitize folder name for collections
                    if asset_type == "collections":
                        if not is_valid_filename(folder):
                            folder = sanitize_filename(folder)

                    # Each duplicate copy's folder name gets its own asset folder
                    # (Kometa matches by folder name)
                    folder_names = [folder] + [
                        n for n in (item.get("extra_folders") or []) if n and n != folder
                    ]

                    # Artwork goes straight to the real destination (never the tmp/ staging), so
                    # the border replacer — which only processes tmp/ — never touches it.
                    art_base = artwork_destination or destination_dir

                    # Artwork (logo/background/square) rides the same box as the poster — one
                    # match filled both — so it needs no separate lookup here.
                    # The matched box's slots are authoritative; artwork-only items have no box.
                    box_slots = (item.get("asset_ref") or {}).get("slots")
                    box_runners = (item.get("asset_ref") or {}).get("slot_runners") or {}
                    if "_artwork_slots" in item:
                        artwork_slots = item["_artwork_slots"]
                    else:
                        artwork_slots = {
                            s: (box_slots or {}).get(s)
                            for s in (SLOT_LOGO, SLOT_BACKGROUND, SLOT_SQUARE)
                            if (box_slots or {}).get(s)
                        }
                        # A show's cards, for the seasons the library has.
                        cards = (box_slots or {}).get("episodes") if asset_type == "shows" else None
                        if cards:
                            listed = {int(s["season_number"]) for s in ((item.get("media_ref") or {}).get("seasons") or []) if s.get("season_number") is not None}
                            cards = {key: path for key, path in cards.items() if not listed or int(key[1:].split("E", 1)[0]) in listed}
                        if cards:
                            artwork_slots["episodes"] = cards
                    # The Include selection filters here, at placement — matching sees the full
                    # slot set so cleanup learns everything the drives source.
                    if artwork_slot_filter is not None:
                        artwork_slots = {s: p for s, p in artwork_slots.items() if s in artwork_slot_filter}
                    if artwork_slots:
                        item["_artwork_slots"] = artwork_slots  # let the caller tally artwork placed

                    # Rename each asset file — walk the item's slots (poster/seasons + artwork),
                    # once per destination folder name.
                    placements: List[tuple] = []
                    for folder_variant in folder_names:
                        if asset_folders:
                            variant_dest_dir = os.path.join(destination_dir, folder_variant)
                            if not os.path.exists(variant_dest_dir) and not dry_run:
                                os.makedirs(variant_dest_dir)
                        else:
                            variant_dest_dir = destination_dir
                        variant_art_dir = os.path.join(art_base, folder_variant) if asset_folders else art_base
                        for placement in _placements_from_files(
                            files, folder_variant, asset_folders, artwork_slots, box_slots
                        ):
                            placements.append((*placement, variant_dest_dir, variant_art_dir))

                    for file, new_file_name, _season_num, _slot, dest_dir, artwork_dest_dir in placements:
                        file_name = os.path.basename(file)
                        # Artwork (logo/background/square) is placed straight to the real dest and
                        # kept out of poster-only tracking (rename messages / style stats); it's
                        # tallied via _artwork_slots.
                        is_artwork = _slot in (SLOT_LOGO, SLOT_BACKGROUND, SLOT_SQUARE, SLOT_EPISODE)
                        target_dir = artwork_dest_dir if is_artwork else dest_dir
                        if is_artwork and asset_folders and not dry_run:
                            os.makedirs(target_dir, exist_ok=True)
                        new_file_path = os.path.join(target_dir, new_file_name)

                        # Skip if already written to this destination in this run (highest-priority entry wins)
                        if new_file_path in written_dest_paths:
                            src_drive = os.path.basename(os.path.dirname(os.path.dirname(file)))
                            src_folder = os.path.basename(os.path.dirname(file))
                            winning_path = written_dest_paths[new_file_path]
                            winning_file = os.path.basename(winning_path)
                            if winning_path == file:
                                # Same source file again: two library entries resolved to this folder
                                # (a server copy that couldn't merge with the arr's), not a poster clash.
                                log_debug(
                                    LogTags.RENAMER,
                                    f"'{new_file_name}' for '{item_name}' was already written from this same file "
                                    f"this run — two library entries resolve to the same folder",
                                    media=item_name, dest=new_file_path, source_file=file_name,
                                )
                            else:
                                log_warning(
                                    LogTags.RENAMER,
                                    f"Skipping '{item_name}' from [{src_drive}/{src_folder}] — "
                                    f"'{new_file_name}' was already written by a higher-priority source this run. "
                                    f"This is normal when multiple sources with different file names match the same media. "
                                    f"Winner: '{winning_file}' | Skipped: '{file_name}'",
                                    media=item_name,
                                    source_folder=src_folder,
                                    drive=src_drive,
                                    dest=new_file_path,
                                    winning_file=winning_file,
                                    skipped_file=file_name,
                                )
                            if not is_artwork:
                                outranked_source_files.append((new_file_path, file))
                            else:
                                artwork_renamed["outranked_files"].append((new_file_path, file))
                            continue

                        # Check if destination exists and is different
                        if os.path.lexists(new_file_path):
                            existing_file = os.path.join(target_dir, new_file_name)
                            try:
                                # filecmp short-circuits on matching size+mtime (copy2 preserves mtime).
                                # os.utime() below syncs mtime for unchanged files so next run is stat-only.
                                if not filecmp.cmp(file, existing_file):
                                    if file_name != new_file_name and not is_artwork:
                                        messages.append(
                                            f"{file_name} -renamed-> {new_file_name}"
                                        )
                                    if not dry_run:
                                        if action_type in ["hardlink", "symlink"]:
                                            os.remove(new_file_path)
                                        self.process_file(file, new_file_path, action_type)
                                        renamed_files.append(new_file_path)
                                        if is_artwork:
                                            _tally_artwork(asset_type, _slot)
                                        processed_source_files.append(file)
                                        item_had_changes = True
                                        # Log the file as it's being renamed
                                        log_info(
                                            LogTags.RENAMER,
                                            f"  → {file_name} → {new_file_name}",
                                            source=file_name, dest=new_file_name
                                        )
                                else:
                                    # Identical — sync mtime so next run's stat-check short-circuits.
                                    if not dry_run:
                                        try:
                                            src_stat = os.stat(file)
                                            os.utime(existing_file, (src_stat.st_atime, src_stat.st_mtime))
                                        except OSError:
                                            pass
                                    processed_source_files.append(file)
                            except FileNotFoundError:
                                if not dry_run:
                                    os.remove(new_file_path)
                                    self.process_file(file, new_file_path, action_type)
                                    renamed_files.append(new_file_path)
                                    if is_artwork:
                                        _tally_artwork(asset_type, _slot)
                                    processed_source_files.append(file)
                                    item_had_changes = True
                                    # Log the file as it's being renamed
                                    log_info(
                                        LogTags.RENAMER,
                                        f"  → {file_name} → {new_file_name}",
                                        source=file_name, dest=new_file_name
                                    )
                        else:
                            # Destination doesn't exist - need to copy
                            if file_name != new_file_name and not is_artwork:
                                messages.append(
                                    f"{file_name} -renamed-> {new_file_name}"
                                )
                            if not dry_run:
                                self.process_file(file, new_file_path, action_type)
                                renamed_files.append(new_file_path)
                                if is_artwork:
                                    _tally_artwork(asset_type, _slot)
                                processed_source_files.append(file)
                                item_had_changes = True
                                # Log the file as it's being renamed
                                log_info(
                                    LogTags.RENAMER,
                                    f"  → {file_name} → {new_file_name}",
                                    source=file_name, dest=new_file_name
                                )

                        written_dest_paths[new_file_path] = file
                        _tmdb_type = "movie" if asset_type == "movies" else ("collection" if asset_type == "collections" else "show")
                        if not is_artwork:
                            winning_source_files[new_file_path] = (
                                file, item["title"], item.get("year"), _tmdb_type, _season_num,
                                item.get("tmdb_id"), item.get("tvdb_id"), item.get("imdb_id"), item.get("poster_url"),
                                item.get("available"),
                            )
                            if _slot == SLOT_POSTER:
                                runner_list = box_runners.get(SLOT_POSTER) or []
                            else:
                                runner_list = (box_runners.get("seasons") or {}).get(_season_num) or []
                            for runner in runner_list:
                                outranked_source_files.append((new_file_path, runner))
                        else:
                            # A card is listed under its episode ('S01E01'), the other pieces under their slot.
                            is_card = _slot == SLOT_EPISODE
                            artwork_renamed["winning_files"][new_file_path] = (
                                file, item["title"], item.get("year"), _tmdb_type, _season_num if is_card else _slot,
                                item.get("tmdb_id"), item.get("tvdb_id"), item.get("imdb_id"), item.get("poster_url"),
                                item.get("available"),
                            )
                            runner_list = (box_runners.get("episodes") or {}).get(_season_num) if is_card else box_runners.get(_slot)
                            for runner in (runner_list or []):
                                artwork_renamed["outranked_files"].append((new_file_path, runner))

                    # Cards of a season another drive won, for episodes that drive has no card for.
                    placed_cards = (artwork_slots or {}).get("episodes") or {}
                    if placed_cards:
                        placed_seasons = {key.split("E", 1)[0] for key in placed_cards}
                        art_dir = os.path.join(art_base, folder_names[0]) if asset_folders else art_base
                        for key, runner_list in (box_runners.get("episodes") or {}).items():
                            if key in placed_cards or key.split("E", 1)[0] not in placed_seasons:
                                continue
                            for runner in runner_list:
                                dest_name = slot_dest_name(SLOT_EPISODE, os.path.splitext(runner)[1], folder_names[0], asset_folders, episode=key)
                                dest_path = os.path.join(art_dir, dest_name)
                                artwork_renamed["outranked_files"].append((dest_path, runner))
                                artwork_renamed["unplaced_files"].setdefault(dest_path, (
                                    runner, item["title"], item.get("year"), "show", key,
                                    item.get("tmdb_id"), item.get("tvdb_id"), item.get("imdb_id"), item.get("poster_url"),
                                    item.get("available"),
                                ))

                    if progress_callback:
                        if item_had_changes:
                            progress_callback(current_item, total_items, f"Renaming: {item_name}")
                        else:
                            progress_callback(current_item, total_items, "Evaluating matches...")
                    
                    if messages:
                        output[asset_type].append(
                            {
                                "title": item["title"],
                                "year": item["year"],
                                "folder": item["folder"],
                                "messages": messages,
                            }
                        )
            else:
                log_debug(LogTags.RENAMER, f"No {asset_type} to rename")
        
        return output, renamed_files, processed_source_files, winning_source_files, outranked_source_files, artwork_renamed

    def _inject_manual_media(self, media_dict: MediaDict, log_tag: str = LogTags.RENAMER) -> None:
        """
        Load manually added media entries from the database and inject them into
        *media_dict* so they participate in the normal poster-renaming pipeline.

        Manual entries represent shows/movies in the library that no other source
        manages. An entry already covered by another source (shared id, or same
        title+year when the entry has no ids) is skipped.
        """
        try:
            from models.manual_media import ManualMediaEntry

            entries = self.db.query(ManualMediaEntry).all()
            if not entries:
                return

            injected_movies = 0
            injected_series = 0
            skipped_covered = 0

            def _covering_entry(existing_entries, entry, normalized):
                for existing in existing_entries:
                    if entry.tmdb_id and existing.get("tmdb_id") == entry.tmdb_id:
                        return existing
                    if entry.tvdb_id and existing.get("tvdb_id") == entry.tvdb_id:
                        return existing
                    if entry.imdb_id and existing.get("imdb_id") and str(existing.get("imdb_id")).lower() == str(entry.imdb_id).lower():
                        return existing
                    if not (entry.tmdb_id or entry.tvdb_id or entry.imdb_id):
                        if existing.get("normalized_title") == normalized and (
                            entry.year is None or existing.get("year") in (None, entry.year)
                        ):
                            return existing
                return None

            for entry in entries:
                title = entry.title or ""
                if not title:
                    continue

                normalized = normalize_titles(title)
                title_variants = generate_title_variants(title)

                id_parts = []
                if entry.imdb_id:
                    id_parts.append(f"{{imdb-{entry.imdb_id}}}")
                if entry.tmdb_id:
                    id_parts.append(f"{{tmdb-{entry.tmdb_id}}}")
                if entry.tvdb_id:
                    id_parts.append(f"{{tvdb-{entry.tvdb_id}}}")
                base_folder = f"{title} ({entry.year})" if entry.year else title
                folder = f"{base_folder} {' '.join(id_parts)}" if id_parts else base_folder

                if entry.media_type == "movie":
                    covered = _covering_entry(media_dict["movies"], entry, normalized)
                    if covered is not None:
                        skipped_covered += 1
                        log_debug(log_tag, f"Manual entry '{title}' already sourced from {covered.get('instance')} — skipped duplicate")
                        continue
                    media_dict["movies"].append({
                        "type": "movies",
                        "title": title,
                        "year": entry.year,
                        "folder": folder,
                        "root_folder": None,
                        "tmdb_id": entry.tmdb_id,
                        "tvdb_id": entry.tvdb_id,
                        "imdb_id": entry.imdb_id,
                        "monitored": True,
                        "normalized_title": normalized,
                        "alternate_titles": title_variants.get("alternate_titles", []),
                        "normalized_alternate_titles": title_variants.get("normalized_alternate_titles", []),
                        "status": "released",
                        "has_file": True,
                        "instance": "Manual",
                        "source": "manual",
                    })
                    injected_movies += 1

                elif entry.media_type == "show":
                    covered = _covering_entry(media_dict["shows"], entry, normalized)
                    if covered is not None:
                        skipped_covered += 1
                        log_debug(log_tag, f"Manual entry '{title}' already sourced from {covered.get('instance')} — skipped duplicate")
                        continue
                    season_numbers: List[int] = []
                    if entry.seasons_json:
                        try:
                            season_numbers = json.loads(entry.seasons_json)
                        except Exception:
                            pass

                    seasons = [
                        {"season_number": s, "season_has_episodes": True, "monitored": True}
                        for s in season_numbers
                    ]

                    media_dict["shows"].append({
                        "type": "shows",
                        "title": title,
                        "year": entry.year,
                        "folder": folder,
                        "root_folder": None,
                        "tmdb_id": entry.tmdb_id,
                        "tvdb_id": entry.tvdb_id,
                        "imdb_id": entry.imdb_id,
                        "monitored": True,
                        "normalized_title": normalized,
                        "alternate_titles": title_variants.get("alternate_titles", []),
                        "normalized_alternate_titles": title_variants.get("normalized_alternate_titles", []),
                        "seasons": seasons,
                        "status": "continuing",
                        "has_episodes": len(seasons) > 0,
                        "instance": "Manual",
                        "source": "manual",
                    })
                    injected_series += 1

            if injected_movies or injected_series or skipped_covered:
                skipped_text = f" ({skipped_covered} already covered by other sources)" if skipped_covered else ""
                log_info(
                    log_tag,
                    f"Injected manual media: {injected_movies} movies, {injected_series} series{skipped_text}",
                    movies=injected_movies, series=injected_series, skipped=skipped_covered,
                )

        except Exception as exc:
            log_warning(log_tag, f"Failed to load manual media entries: {exc}")

    def get_media_from_instances(self, log_tag: str = LogTags.RENAMER, setting_key: str = "asset_renamer_libraries") -> MediaDict:
        """
        Get media from configured Plex/Radarr/Sonarr instances.
        
        Args:
            log_tag: Tag to use for logging (LogTags constant, default: LogTags.RENAMER)
            setting_key: Settings key for library filter (default: "asset_renamer_libraries")
        
        Returns:
            Dictionary of media by type (movies, series, collections).
        """
        media_dict: MediaDict = {group: [] for group in MEDIA_GROUPS}
        self._media_fetch_failed_types = set()
        self._collection_movies = {}

        # Load selected libraries setting
        selected_libraries_setting = get_setting(self.db, setting_key)
        selected_libraries = None
        if selected_libraries_setting and selected_libraries_setting.value:
            try:
                selected_libraries = json.loads(selected_libraries_setting.value)
                if selected_libraries:
                    log_info(log_tag, f"Using library filter: {len(selected_libraries)} libraries selected ({setting_key})")
                elif selected_libraries == []:
                    log_warning(log_tag, f"{setting_key} has an EMPTY library selection — no media-server libraries will be sourced for this run")
            except Exception as e:
                log_error(log_tag, f"Error parsing {setting_key}: {e}")

        # Media server instances (supports both formats for backward compatibility)
        media_server_instances: List[Dict[str, Any]] = []
        plex_instances = get_setting(self.db, "plex_instances")

        if plex_instances and plex_instances.value:
            # New format: instances array (supports multiple Plex/Jellyfin servers)
            try:
                media_server_instances = json.loads(plex_instances.value)
            except Exception as e:
                log_error(LogTags.RENAMER, f"Error parsing plex_instances: {e}")
        else:
            # Old format: separate url/token fields (single Plex server)
            plex_url_setting = get_setting(self.db, "plex_url")
            plex_token_setting = get_setting(self.db, "plex_token")

            if plex_url_setting and plex_token_setting and plex_url_setting.value and plex_token_setting.value:
                media_server_instances = [
                    {"name": "Plex", "url": plex_url_setting.value, "api_key": plex_token_setting.value}
                ]

        # One connect per instance: collections (before the arrs) and movies/shows
        # (after them, so arr entries win the first-wins merge) reuse the same client.
        fetch_media_from_servers = bool(media_server_instances) and media_server_media_source_enabled(self.db)
        media_server_clients: List[Tuple[Dict[str, Any], Any]] = []
        for instance in media_server_instances:
            purpose = "collections and movies/shows" if fetch_media_from_servers else "collections"
            client = self._connect_media_server(instance, log_tag, purpose)
            if client is None:
                if fetch_media_from_servers:
                    self._media_fetch_failed_types.update(LIBRARY_GROUPS)
                self._collections_unanswered(instance, log_tag)
                continue
            media_server_clients.append((instance, client))
            self._fetch_media_server_collections(
                instance,
                media_dict,
                log_tag,
                selected_libraries,
                client=client,
            )

        self._fetch_arr_media("radarr_instances", "radarr", "movies", media_dict, log_tag)
        self._fetch_arr_media("sonarr_instances", "sonarr", "shows", media_dict, log_tag)

        # Media-server movies/shows (arr-less installs, or hybrid via the toggle).
        # Fetched after the arrs so arr entries win the first-wins duplicate merge.
        if fetch_media_from_servers:
            log_info(log_tag, "Media-server media source is enabled; fetching movies/shows from media server libraries")
            for instance, client in media_server_clients:
                self._fetch_media_server_media(
                    instance,
                    media_dict,
                    log_tag,
                    selected_libraries,
                    client=client,
                )

        # Deduplicate and merge media from multiple instances
        # This matches DAPS behavior: combine season lists from multiple Sonarr instances
        media_dict["movies"] = self._merge_duplicate_movies(media_dict["movies"], log_tag)
        media_dict["shows"] = self._merge_duplicate_series(media_dict["shows"], log_tag)
        media_dict["collections"] = self._merge_duplicate_collections(media_dict["collections"], log_tag)

        # Plex collections carry no TMDB id (unlike Radarr movies / Sonarr series).
        # Match them against TMDB's collection search so they get the same id +
        # poster treatment downstream (stats, unmatched, community lists).
        self._enrich_collections_with_tmdb(media_dict, log_tag)

        # Inject manually added media entries (items in Plex not managed by Sonarr/Radarr)
        self._inject_manual_media(media_dict, log_tag)

        return media_dict

    def _fetch_arr_media(
        self,
        setting_key: str,
        arr_type: str,
        media_type: str,
        media_dict: MediaDict,
        log_tag: str,
    ) -> None:
        """Append every configured instance's media; one that is unreachable or returns
        nothing marks its type as failed so cleanup never prunes those folders."""
        setting = get_setting(self.db, setting_key)
        if not setting or not setting.value:
            return
        label = arr_type.capitalize()
        for instance in json.loads(setting.value):
            name = instance.get("name", label)
            try:
                client = create_arr_client(instance["url"], instance["api_key"], arr_type, self.logger)
                # include_unmonitored=True matches DAPS: unmonitored items and seasons still get posters
                results = client.get_parsed_media(include_unmonitored=True) if client and client.connect_status else []
            except Exception as e:
                log_error(log_tag, f"Error getting {label} data from '{name}': {e}")
                results = []
            if not results:
                self._media_fetch_failed_types.add(media_type)
                log_warning(
                    log_tag,
                    f"{label} '{name}' ({instance['url']}) returned no media (unreachable or empty); "
                    f"{media_type} folders are protected from cleanup this run",
                )
                continue
            for item in results:
                item["instance"] = name
            media_dict[media_type].extend(results)

    def _enrich_collections_with_tmdb(
        self, media_dict: MediaDict, log_tag: str = LogTags.RENAMER
    ) -> None:
        """Attach a TMDB id, a poster and TMDB's English name to media-server collections.

        A collection its server names the TMDB id of keeps that id. Any other is looked up
        in TMDB's collection search under the name the server gives it, asked in its
        library's language (a German library has "Harry Potter Filmreihe") and then in
        English (one made by hand or by a tool can be "Harry Potter" in any library). Only
        an exact normalized-title match counts (``tmdb_collections_named``). When TMDB holds
        more than one collection under that name, the one this collection's movies are part
        of is taken, never the first listed. Everything else stays a "custom" collection.

        The id goes on ``tmdb_id_ref`` — deliberately NOT ``tmdb_id`` — so the poster matcher
        (which branches on ``media.get("tmdb_id")`` and would lock collections to their id)
        keeps matching a collection by name first, while ``media_source_refs`` still surfaces
        the id for lists/requests. TMDB's English name joins the collection's other titles,
        because that is how the drives name a collection poster.

        Answers are cached so scheduled runs don't re-query TMDB every time. A non-match
        stays cached until the collection is renamed or its library's language changes; a
        lookup TMDB or the server did not answer is not a non-match and is asked again on
        the next run. Such a collection is marked ``tmdb_unanswered``: without TMDB's name
        for it the drives cannot be matched to it, so cleanup keeps what it has. Once TMDB
        is taken to be down (``_read_tmdb``) the rest are marked the same without being sent.
        """
        collections = media_dict.get("collections", [])
        pending = [c for c in collections if not c.get("tmdb_id")]
        if not pending:
            return

        api_key = tmdb.saved_key(self.db)
        if not api_key:
            log_info(
                log_tag,
                f"Skipping TMDB collection matching for {len(pending)} collection(s): no TMDB API key configured",
                count=len(pending),
            )
            return

        # Load the persistent cache: normalized title, or "tmdb:<id>" for a collection its
        # server gave the id of -> {tmdb_id, poster_url, name, asked}. A null tmdb_id is a
        # remembered non-match (custom collection); "asked" is the language it was asked in.
        cache: Dict[str, Dict[str, Any]] = {}
        cache_setting = get_setting(self.db, "poster_collection_tmdb_cache")
        if cache_setting and cache_setting.value:
            try:
                loaded = json.loads(cache_setting.value)
                if isinstance(loaded, dict):
                    cache = loaded
            except json.JSONDecodeError:
                cache = {}

        matched = 0
        unanswered = 0
        not_asked = 0
        cache_dirty = False
        self._tmdb_failed_in_a_row = 0

        for collection in pending:
            title = str(collection.get("title") or "").strip()
            if not title:
                continue
            down = self._tmdb_failed_in_a_row >= tmdb.DOWN_AFTER_FAILURES_IN_A_ROW
            known = collection.get("tmdb_id_ref")
            asked = "" if known else _tmdb_language(collection.get("language"))
            key = f"tmdb:{known}" if known else normalize_titles(title)

            entry = cache.get(key)
            if entry is None or (not entry.get("tmdb_id") and entry.get("asked", "") != asked):
                if known:
                    entry = {"tmdb_id": known, "poster_url": None}
                else:
                    try:
                        entry = self._look_up_collection(collection, asked, api_key)
                    except (tmdb.TmdbError, _NoAnswer) as e:
                        log_debug(log_tag, f"TMDB collection lookup got no answer for '{title}': {e}", title=title, error=str(e))
                        collection["tmdb_unanswered"] = True
                        unanswered += 1
                        not_asked += down
                        continue
                cache[key] = entry
                cache_dirty = True

            if not entry.get("tmdb_id"):
                continue

            # A name found in another language, or an id from the server, says nothing of the English name
            if (known or entry.get("asked")) and "name" not in entry:
                english = self._tmdb_collection_in_english(entry["tmdb_id"], api_key, log_tag)
                if english is not None:
                    entry["name"] = str(english.get("name") or "")
                    poster_path = english.get("poster_path")
                    if not entry.get("poster_url") and isinstance(poster_path, str) and poster_path:
                        entry["poster_url"] = tmdb.image_url(poster_path, "w185")
                    cache_dirty = True
                else:
                    collection["tmdb_unanswered"] = True
                    unanswered += 1
                    not_asked += down

            # tmdb_id_ref (not tmdb_id) keeps this off the poster matcher.
            collection["tmdb_id_ref"] = entry["tmdb_id"]
            if entry.get("poster_url"):
                collection["poster_url"] = entry["poster_url"]
            if entry.get("name"):
                _add_collection_titles(collection, entry["name"])
            matched += 1

        if cache_dirty:
            try:
                upsert_setting(self.db, "poster_collection_tmdb_cache", json.dumps(cache))
                self.db.commit()
            except Exception as e:
                self.db.rollback()
                log_warning(log_tag, f"Could not persist collection TMDB cache: {e}", error=str(e))

        if not_asked:
            log_warning(
                log_tag,
                f"TMDB did not answer {tmdb.DOWN_AFTER_FAILURES_IN_A_ROW} requests in a row, "
                f"so {not_asked} collection(s) were not asked about this run",
                not_asked=not_asked,
            )
        not_answered = f"; no answer for {unanswered}, asked again on the next run" if unanswered else ""
        log_info(
            log_tag,
            f"TMDB collection matching: {matched}/{len(pending)} collection(s) matched to a TMDB collection{not_answered}",
            matched=matched, total=len(pending), unanswered=unanswered,
        )

    def _look_up_collection(self, collection: Dict[str, Any], asked: str, api_key: str) -> Dict[str, Any]:
        """What to remember of a collection looked up on TMDB by its name: its cache entry,
        with no TMDB id when TMDB has no such collection. Raises ``tmdb.TmdbError`` or
        ``_NoAnswer`` when the lookup got no answer."""
        server_title = str(collection.get("server_title") or collection.get("title") or "")
        found_in = asked
        named = self._search_tmdb_collection(server_title, api_key, asked)
        if not named and asked:
            # A collection made by hand or by a tool can carry TMDB's English name in any library
            named = self._search_tmdb_collection(server_title, api_key)
            found_in = "" if named else asked

        result = named[0] if len(named) == 1 else None
        english: Dict[str, Any] = {}
        if len(named) > 1:
            result, english = self._tmdb_collection_of_its_movies(named, collection, api_key)

        raw_id = (result or {}).get("id")
        poster_path = (result or {}).get("poster_path") or english.get("poster_path")
        entry: Dict[str, Any] = {
            "tmdb_id": int(raw_id) if isinstance(raw_id, int) else None,
            "poster_url": tmdb.image_url(poster_path, "w185") if isinstance(poster_path, str) and poster_path else None,
        }
        if found_in:
            entry["asked"] = found_in
            if result and english:
                entry["name"] = str(english.get("name") or "")
        return entry

    def _tmdb_collection_of_its_movies(
        self, named: List[Dict[str, Any]], collection: Dict[str, Any], api_key: str
    ) -> Tuple[Optional[Dict[str, Any]], Dict[str, Any]]:
        """Of the TMDB collections under one name, the one a server's collection is: the only
        one any of its movies is part of, as its search result and what TMDB says of it in
        English. (None, {}) when its movies do not settle it."""
        ask_server = self._collection_movies.get((str(collection.get("instance") or ""), str(collection.get("normalized_title") or "")))
        if ask_server is None:
            raise _NoAnswer("its movies are not known")
        try:
            movies = ask_server()
        except Exception as e:
            raise _NoAnswer(f"its server did not list its movies: {e}") from e

        holding = []
        for result in named:
            english = self._tmdb_collection(result.get("id"), api_key)
            parts = {part.get("id") for part in english.get("parts") or [] if isinstance(part, dict)}
            if movies & parts:
                holding.append((result, english))
        return holding[0] if len(holding) == 1 else (None, {})

    def _search_tmdb_collection(self, title: str, api_key: str, language: str = "") -> List[Dict[str, Any]]:
        """Query TMDB's collection search and return every exact-title match. TMDB answers
        with names in ``language``, so that must be the language the title is in. Raises
        ``tmdb.TmdbError`` when TMDB did not answer."""
        path, asked = tmdb.search_request("collection", title, include_adult="false", **({"language": language} if language else {}))
        data = self._read_tmdb(path, {"api_key": api_key, **asked})

        results = data.get("results") if isinstance(data, dict) else None
        if not isinstance(results, list):
            return []
        return tmdb_collections_named(title, results)

    def _tmdb_collection(self, tmdb_id: Any, api_key: str) -> Dict[str, Any]:
        """What TMDB says of a collection in English, its movies included. Raises
        ``tmdb.TmdbError`` when TMDB did not answer."""
        data = self._read_tmdb(f"/collection/{tmdb_id}", {"api_key": api_key, "language": "en-US"})
        return data if isinstance(data, dict) else {}

    def _read_tmdb(self, path: str, params: Dict[str, Any]) -> Any:
        """One of a run's collection requests to TMDB, sent again when it fails. Once
        ``tmdb.DOWN_AFTER_FAILURES_IN_A_ROW`` of them in a row got no answer, TMDB is taken
        to be down and is not asked again this run. Raises ``tmdb.TmdbError`` when TMDB did
        not answer or was not asked."""
        if self._tmdb_failed_in_a_row >= tmdb.DOWN_AFTER_FAILURES_IN_A_ROW:
            raise tmdb.TmdbError("TMDB is not asked again this run")
        try:
            data = tmdb.read(path, params, timeout=20, retry=tmdb.RETRY_IN_A_RUN)
        except tmdb.TmdbError as error:
            # Only a failure the rule sends again says TMDB may be down; a 404 is an answer
            self._tmdb_failed_in_a_row = self._tmdb_failed_in_a_row + 1 if tmdb.RETRY_IN_A_RUN.covers(error) else 0
            raise
        self._tmdb_failed_in_a_row = 0
        return data

    def _tmdb_collection_in_english(self, tmdb_id: int, api_key: str, log_tag: str = LogTags.RENAMER) -> Optional[Dict[str, Any]]:
        """What TMDB says of a collection in English, None when it did not answer."""
        try:
            return self._tmdb_collection(tmdb_id, api_key) or None
        except tmdb.TmdbError as e:
            log_debug(log_tag, f"TMDB did not answer for collection {tmdb_id}: {e}", tmdb_id=tmdb_id, error=str(e))
            return None

    def rename_posters(
        self,
        source_dirs: List[str],
        destination_dir: str,
        action_type: str = "copy",
        asset_folders: bool = True,
        dry_run: bool = False,
        use_temp_folder: bool = False,
        progress_callback: Optional[WorkflowProgressCallback] = None,
        target_media_type: Optional[str] = None,
        target_title: Optional[str] = None,
        target_year: Optional[int] = None,
        target_tmdb_id: Optional[int] = None,
        target_tvdb_id: Optional[int] = None,
        target_imdb_id: Optional[str] = None,
        target_season_number: Optional[int] = None,
        library_setting_key: str = "asset_renamer_libraries",
        media_dict: Optional[MediaDict] = None,
        artwork_boxes: Optional[List[Dict[str, Any]]] = None,
        artwork_slot_filter: Optional[set] = None,
    ) -> Dict[str, Any]:
        """
        Main method to rename posters.

        artwork_boxes: scanned artwork items, merged into the poster asset list so ONE match
        covers an item's poster and its logo/background/square (they're slots on the same box).

        media_dict: pre-fetched media to reuse (the merged Asset Renamer fetches once and
        injects it into both passes); when None, this method fetches it itself.
        
        Args:
            source_dirs: List of source directories containing posters.
            destination_dir: Destination directory for renamed posters.
            action_type: File operation type.
            asset_folders: Whether to use asset folders.
            dry_run: If True, simulate without making changes.
            use_temp_folder: If True, use 'tmp' subdirectory for workflow integration with border_replacer.
            progress_callback: Optional callback function(phase, current, total, message) for progress updates.
            
        Returns:
            Dictionary with results including output messages and stats.
        """
        try:
            # Log section start
            log_section_start(LogTags.RENAMER, "Asset Renamer Starting")
            
            # If using temp folder (for border_replacer workflow), create tmp subdirectory
            actual_destination = destination_dir
            if use_temp_folder:
                actual_destination = os.path.join(destination_dir, "tmp")
                log_info(LogTags.RENAMER, f"Using temp folder for border replacer workflow: {actual_destination}")
            
            # Create destination directory if it doesn't exist (parents included, so a
            # first run creates the destination itself, not just tmp/ inside it)
            if not os.path.exists(actual_destination):
                log_info(LogTags.RENAMER, f"Creating destination directory: {actual_destination}")
                if not dry_run:
                    try:
                        os.makedirs(actual_destination, exist_ok=True)
                    except OSError as e:
                        raise FileNotFoundError(
                            f"Could not create destination directory: {actual_destination} ({e})\n"
                            "Please ensure the destination folder is mounted correctly in Docker."
                        ) from e
            
            if dry_run:
                log_info(LogTags.RENAMER, "DRY RUN - NO CHANGES WILL BE MADE")
            
            # Phase 1: Gather poster assets (15-30%). The merged Asset Renamer job spends
            # 0-15% on its media fetch + artwork scan before this method is entered.
            if progress_callback:
                progress_callback("gathering", 15, 100, "Gathering poster files...")

            def _gather_progress(dir_index: int, dir_total: int, dir_name: str) -> None:
                if progress_callback and dir_total > 0:
                    progress = 15 + int((dir_index / dir_total) * 15)
                    progress_callback("gathering", progress, 100, f"Gathering posters: {dir_name}")

            # A pass for one title merges only the boxes that could end in that title's groups
            may_end_in_target = self._may_end_in_target(
                target_title=target_title, target_year=target_year, target_tmdb_id=target_tmdb_id,
                target_tvdb_id=target_tvdb_id, target_imdb_id=target_imdb_id)
            artwork_to_merge = list(artwork_boxes or [])

            log_info(LogTags.RENAMER, "Gathering all the posters, please wait...")
            if may_end_in_target:
                def narrow(per_drive: List[List[Dict[str, Any]]]) -> List[List[Dict[str, Any]]]:
                    nonlocal artwork_to_merge
                    *per_drive, artwork_to_merge = boxes_merged_with([*per_drive, artwork_to_merge], may_end_in_target)
                    return per_drive

                assets_dict, prefix_index = get_assets_files(source_dirs, per_dir_callback=_gather_progress, narrow=narrow)
            else:
                assets_dict, prefix_index = get_assets_files(source_dirs, per_dir_callback=_gather_progress)

            # Nothing kept by a narrowing is not "no assets": the target filter below says no source matched
            if assets_dict is None or (not assets_dict and not may_end_in_target):
                return {
                    "success": False,
                    "error": "No assets found in the source directories"
                }

            # Artwork joins the SAME asset list and index, so match_assets_to_media runs once
            # and a matched item's box carries its poster, seasons AND artwork slots. Artwork
            # boxes are type-less and fill disjoint slots, so they never contest a poster.
            # Before the webhook narrowing, so a title's artwork joins the poster it joins in a full run.
            if artwork_boxes:
                if progress_callback:
                    progress_callback("merging", 30, 100, "Merging artwork into the poster index...")
                log_phase(LogTags.MERGE, f"Merging {len(artwork_to_merge)} artwork item(s) into the poster index")
                for box in artwork_to_merge:
                    # log_new=False: the artwork scan already logged each of these per item.
                    merge_assets([box], assets_dict, prefix_index, log_new=False, tmdb_year_guard=True)
                log_info(
                    LogTags.RENAMER,
                    f"Merged {len(artwork_to_merge)} artwork item(s) into the asset index",
                    artwork_items=len(artwork_to_merge),
                )

            if target_media_type or target_title or target_tmdb_id or target_tvdb_id or target_imdb_id:
                assets_dict, prefix_index = self._filter_assets_for_target(
                    assets_dict,
                    target_media_type=target_media_type,
                    target_title=target_title,
                    target_year=target_year,
                    target_tmdb_id=target_tmdb_id,
                    target_tvdb_id=target_tvdb_id,
                    target_imdb_id=target_imdb_id,
                    target_season_number=target_season_number,
                )

                if not assets_dict:
                    return {
                        "success": False,
                        "error": "No source assets matched webhook target",
                    }

                log_info(
                    LogTags.RENAMER,
                    f"Webhook-targeted rename: narrowed scope to {len(assets_dict)} asset group(s)",
                    target_media_type=target_media_type,
                    target_title=target_title,
                    target_year=target_year,
                    target_season_number=target_season_number,
                )


            # Phase 1.5: Prepare for processing (track all source files, let rename_files decide what to do)
            if progress_callback:
                progress_callback("preparing", 35, 100, "Preparing files for evaluation...")
            
            # Collect all source file paths - we'll check each one during rename
            all_source_files = set()
            for asset in assets_dict:
                all_source_files.update(asset['files'])
            
            total_files = len(all_source_files)
            log_info(LogTags.RENAMER, f"Found {total_files} source poster files", count=total_files)
            
            # Note: We don't filter assets_dict here based on DB status
            # Instead, we let rename_files check each destination file individually
            # This allows precise detection of missing/changed destination files
            
            # Phase 2: Get media from instances — only a real phase when media wasn't
            # injected (the merged Asset Renamer fetches before calling this method).
            if media_dict is None:
                if progress_callback:
                    progress_callback("fetching", 35, 100, "Fetching media from configured instances...")
                log_info(LogTags.RENAMER, "Fetching media from configured instances...")
                media_dict = self.get_media_from_instances(setting_key=library_setting_key)

            if not any(media_dict.values()):
                return {
                    "success": False,
                    "error": "No media found. Check Settings → Media tab to configure your media server/Radarr/Sonarr."
                }
            
            # Phase 3: Match assets to media (40-50%)
            if progress_callback:
                progress_callback("matching", 40, 100, "Matching assets to media...")
            
            log_info(LogTags.RENAMER, "Matching assets to media, please wait...")
            
            # Log details before matching for debugging
            media_counts = {k: len(v) for k, v in media_dict.items() if v}
            total_media = sum(media_counts.values())
            total_assets = len(assets_dict)
            
            log_info(
                LogTags.RENAMER,
                f"Matching {total_assets} assets against {total_media} media items "
                f"(movies: {media_counts.get('movies', 0)}, series: {media_counts.get('shows', 0)}, "
                f"collections: {media_counts.get('collections', 0)})"
            )
            
            matched_assets = match_assets_to_media(
                media_dict,
                prefix_index,
                strict_folder_match=False,
                label="poster + artwork sources" if artwork_boxes else "poster sources",
            )
            
            if not matched_assets or not any(matched_assets.values()):
                # Log detailed diagnostic information
                log_error(LogTags.RENAMER, "No assets matched to media - diagnostic info:")
                log_error(LogTags.RENAMER, f"  Assets found: {total_assets}")
                log_error(LogTags.RENAMER, f"  Media items: {total_media} total")
                for media_type, count in media_counts.items():
                    log_error(LogTags.RENAMER, f"    - {media_type}: {count}")
                
                # Show sample assets and media for debugging
                if assets_dict and len(assets_dict) > 0:
                    sample_asset = assets_dict[0]
                    log_error(
                        LogTags.RENAMER,
                        f"  Sample asset: '{sample_asset.get('title', 'N/A')}' "
                        f"(year: {sample_asset.get('year', 'N/A')}, "
                        f"type: {sample_asset.get('type', 'N/A')}, "
                        f"tmdb: {sample_asset.get('tmdb_id', 'N/A')})"
                    )
                
                for media_type in MEDIA_GROUPS:
                    if media_dict.get(media_type) and len(media_dict[media_type]) > 0:
                        sample_media = media_dict[media_type][0]
                        log_error(
                            LogTags.RENAMER,
                            f"  Sample {media_type}: '{sample_media.get('title', 'N/A')}' "
                            f"(year: {sample_media.get('year', 'N/A')}, "
                            f"tmdb: {sample_media.get('tmdb_id', 'N/A')}, "
                            f"folder: {sample_media.get('folder', 'N/A')})"
                        )
                        break
                
                return {
                    "success": False,
                    "error": f"No assets matched to media. Found {total_assets} assets and {total_media} media items but no matches. Check logs for details."
                }

            # Apply drive-pin overrides before placement so stats and parity follow the swap.
            apply_poster_overrides(self.db, matched_assets, media_dict)

            # Phase 4: Rename files (50-100%)
            if progress_callback:
                progress_callback("renaming", 50, 100, "Renaming and organizing files...")
            
            # Create nested callback for rename progress
            def rename_progress(current: int, total: int, status_message: str) -> None:
                if progress_callback:
                    # Map 0-total to 50-100%
                    progress = 50 + int((current / total) * 50)
                    progress_callback("renaming", progress, 100, status_message)
            
            output, renamed_files, processed_source_files, winning_source_files, outranked_source_files, artwork_renamed = self.rename_files(
                matched_assets,
                actual_destination,  # Use actual_destination (may be tmp folder)
                action_type,
                asset_folders,
                dry_run,
                progress_callback=rename_progress,
                artwork_destination=destination_dir,  # real dest, so artwork bypasses tmp/ + border
                artwork_slot_filter=artwork_slot_filter,
            )
            
            # Log what actually happened
            files_copied = len(renamed_files)
            files_skipped = len(processed_source_files) - files_copied
            log_info(
                LogTags.RENAMER,
                f"Results: {files_copied} files copied/updated, {files_skipped} already in place",
                copied=files_copied, skipped=files_skipped
            )
            
            # Calculate stats
            total_renamed = sum(len(items) for items in output.values())
            
            # "artwork" = files actually written this run, so it means the same thing as the
            # poster counts (which only include items that changed). The resolved-slot total —
            # how much artwork is matched for the library — is reported separately; conflating
            # the two made a no-op run claim it had placed the whole library.
            artwork_matched = sum(
                count_artwork_slots(it.get("_artwork_slots"))
                for atype in matched_assets
                for it in matched_assets[atype]
            )
            stats = {
                "total_assets": len(assets_dict),
                "total_media": sum(len(v) for v in media_dict.values()),
                "total_matched": total_renamed,
                "already_placed": files_skipped,
                "movies": len(output.get("movies", [])),
                "shows": len(output.get("shows", [])),
                "collections": len(output.get("collections", [])),
                "artwork": artwork_renamed["total"],
                "artwork_by_media": artwork_renamed["by_media"],
                "artwork_by_type": artwork_renamed["by_type"],
                "artwork_matched": artwork_matched,
            }
            
            # Build per-style breakdown from winning source files
            from models.poster import Poster
            from models.drive import Drive
            from datetime import datetime, timezone

            # Drive lookup by source-path prefix (longest wins) — shared by the style
            # breakdown and the processed-marking below. Replaces per-file joins against
            # the poster index's stored paths, which missed whenever a drive's rows were
            # absent or spelled differently than the scan (styles binned as "Unknown",
            # rows left forever unprocessed).
            drives_by_prefix: List[tuple] = []
            for drive in self.db.query(Drive).all():
                prefix = str(drive.get_local_path(validate=False)).rstrip(os.sep) + os.sep
                drives_by_prefix.append((prefix, drive))
            drives_by_prefix.sort(key=lambda entry: (-len(entry[0]), entry[0]))

            def _drive_of(path: str):
                for prefix, mapped_drive in drives_by_prefix:
                    if path.startswith(prefix):
                        return mapped_drive
                return None

            style_counts: Dict[str, int] = {}
            style_fallbacks: Dict[str, List[Dict]] = {}  # style -> list of {title, year, type, season}
            drive_usage: Dict[str, Dict] = {}  # drive_id -> {drive_id, name, style, count}

            if winning_source_files:
                for dest_path, entry in winning_source_files.items():
                    src_file, title, year, tmdb_type, season, f_tmdb_id, f_tvdb_id, f_imdb_id, f_poster_url, f_available = entry
                    src_drive = _drive_of(str(src_file))
                    style = (src_drive.style_type or "Unknown") if src_drive else "Unknown"

                    style_counts[style] = style_counts.get(style, 0) + 1
                    style_fallbacks.setdefault(style, []).append({
                        "title": title,
                        "year": year,
                        "type": tmdb_type,
                        "season": season,
                        "tmdb_id": f_tmdb_id,
                        "tvdb_id": f_tvdb_id,
                        "imdb_id": f_imdb_id,
                        "poster_url": f_poster_url,
                        "available": f_available,
                        "drive_id": src_drive.drive_id if src_drive else None,
                        "file": str(src_file),
                    })
                    if src_drive:
                        usage = drive_usage.setdefault(src_drive.drive_id, {
                            "drive_id": src_drive.drive_id,
                            "name": src_drive.display_name or src_drive.name,
                            "style": "Custom" if src_drive.is_custom else style,
                            "count": 0,
                            "outranked": 0,
                        })
                        usage["count"] += 1

            # Matched-but-lost tally: a drive counts once per destination, and never
            # against a destination it won itself (its own duplicate file losing).
            # The winning entry names the same media the loser matched, so its metadata
            # doubles as the outranked item list.
            drive_outranked: Dict[str, List[Dict]] = {}  # drive_id -> [{title, year, ...}]
            outranked_seen: set = set()
            for dest_path, src_file in outranked_source_files:
                src_drive = _drive_of(str(src_file))
                if not src_drive or (dest_path, src_drive.drive_id) in outranked_seen:
                    continue
                win_entry = winning_source_files.get(dest_path)
                win_drive = _drive_of(str(win_entry[0])) if win_entry else None
                if win_drive and win_drive.drive_id == src_drive.drive_id:
                    continue
                outranked_seen.add((dest_path, src_drive.drive_id))
                usage = drive_usage.setdefault(src_drive.drive_id, {
                    "drive_id": src_drive.drive_id,
                    "name": src_drive.display_name or src_drive.name,
                    "style": "Custom" if src_drive.is_custom else (src_drive.style_type or "Unknown"),
                    "count": 0,
                    "outranked": 0,
                })
                usage["outranked"] += 1
                if win_entry:
                    _, w_title, w_year, w_type, w_season, w_tmdb, w_tvdb, w_imdb, w_poster, w_avail = win_entry
                    drive_outranked.setdefault(src_drive.drive_id, []).append({
                        "title": w_title,
                        "year": w_year,
                        "type": w_type,
                        "season": w_season,
                        "tmdb_id": w_tmdb,
                        "tvdb_id": w_tvdb,
                        "imdb_id": w_imdb,
                        "poster_url": w_poster,
                        "available": w_avail,
                        # The LOSER's own file — the preview should show what this drive offers.
                        "file": str(src_file),
                    })

            stats["style_counts"] = style_counts
            stats["style_fallbacks"] = style_fallbacks
            stats["drive_usage"] = sorted(drive_usage.values(), key=lambda u: (-u["count"], -u["outranked"]))
            stats["drive_outranked"] = drive_outranked
            stats.update(build_artwork_drive_usage(self.db, artwork_renamed))

            # Phase 6: Mark files as processed in DB (if not dry run)
            if not dry_run and processed_source_files:
                if progress_callback:
                    progress_callback("finalizing", 95, 100, "Updating processing status...")
                
                log_info(
                    LogTags.RENAMER,
                    f"Marking {len(processed_source_files)} source files as processed...",
                    count=len(processed_source_files)
                )
                
                now = datetime.now(timezone.utc)
                marked_count = 0
                drives_updated = set()

                # Mark source files that were actually processed (copied or verified as
                # identical) — stamped by (drive, file name), the sync engine's own row
                # identity, batched per drive. The old per-file stored-path lookup missed
                # whenever the index's spelling drifted from the scan's.
                names_by_drive: Dict[str, set] = {}
                for file_path in processed_source_files:
                    src_drive = _drive_of(str(file_path))
                    if src_drive:
                        names_by_drive.setdefault(src_drive.drive_id, set()).add(os.path.basename(file_path))

                for drive_id, names in names_by_drive.items():
                    name_list = sorted(names)
                    drive_marked = 0
                    # Chunked IN() to stay under SQLite's bound-parameter limit.
                    for start in range(0, len(name_list), 500):
                        drive_marked += (
                            self.db.query(Poster)
                            .filter(Poster.drive_id == drive_id, Poster.file_name.in_(name_list[start:start + 500]))
                            .update({"last_processed": now}, synchronize_session=False)
                        )
                    if drive_marked:
                        marked_count += drive_marked
                        drives_updated.add(drive_id)

                self.db.commit()
                
                # Update drive stats
                for drive_id in drives_updated:
                    drive = self.db.query(Drive).filter(Drive.drive_id == drive_id).first()
                    if drive:
                        drive.last_rename_processed = now
                
                self.db.commit()
                
                log_success(
                    LogTags.RENAMER,
                    f"Marked {marked_count} files as processed across {len(drives_updated)} drives",
                    marked=marked_count, drives=len(drives_updated)
                )
            
            # Log completion
            mode = "DRY RUN" if dry_run else action_type.upper()
            log_success(
                LogTags.RENAMER,
                f"Completed: {stats['total_matched']} poster(s) placed this run, {stats['already_placed']:,} already in place "
                f"(new — Movies: {stats['movies']}, Series: {stats['shows']}, Collections: {stats['collections']}) - Mode: {mode}",
                matched=stats['total_matched'], movies=stats['movies'], 
                series=stats['shows'], collections=stats['collections'], mode=mode
            )
            
            log_section_end(LogTags.RENAMER, "Asset Renamer Complete")
            
            # The match verdicts, for cleanup: which artwork types / poster slots the drives
            # source per item. Handing this across means one library match per run and no
            # place/prune disagreement.
            from services.artwork_scan import sourced_types_from_matched
            return {
                "success": True,
                "output": output,
                "renamed_files": renamed_files,
                "stats": stats,
                "dry_run": dry_run,
                "destination_dir": actual_destination,
                "using_temp_folder": use_temp_folder,
                "poster_sourced": sourced_poster_slots_from_matched(matched_assets),
                "artwork_sourced": sourced_types_from_matched(matched_assets) if artwork_boxes else {},
            }
            
        except Exception as e:
            # Provide detailed error context
            error_msg = f"{type(e).__name__}: {str(e)}"
            error_detail = traceback.format_exc()
            log_error(LogTags.RENAMER, f"Error during poster renaming: {error_msg}\n{error_detail}")
            log_section_end(LogTags.RENAMER, "Asset Renamer Failed")
            return {
                "success": False,
                "error": error_msg
            }
