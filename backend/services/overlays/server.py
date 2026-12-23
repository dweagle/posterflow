"""Overlays: status and rating badges on the media servers' posters and episode cards,
composed from Posterflow's own poster files.

The destination folder holds the clean poster Posterflow placed for each item (what the
renamer and border replacer produced) and the uploader pushes it to the servers. Overlays
badge that file, never the server's copy:
- at upload time the uploader asks the engine for the composite and pushes it instead
  (one upload, nothing downloaded);
- a run re-composes the items whose badge changed (a show's status moved on, settings were
  edited) from the same file and uploads;
- removing overlays uploads the clean file again.
Items without a Posterflow poster are left alone. State per item: the badge signature, the
source file and its hash, and the hash of the composite on the server.

An episode's card the uploader has sent is badged like a poster. A card file that was never
uploaded is not looked at. An episode with no uploaded card is left alone, unless
`badge_server_cards` is on: then a card overlay badges the card the media server has for it,
and removing it puts the server's own card back. A frame a server cut from the video is not
a card of its own. An episode with nothing else is badged on it while `badge_video_frames` is
on, and its server is asked for a card of its own to move the badge to: at every run while the
episode is new, once a week after that. With it off the episode waits until its server has one."""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import tempfile
import threading
import time
from contextlib import nullcontext
from dataclasses import replace
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from PIL import Image, ImageOps
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from core.app_timezone import today_in_app_tz
from core.job_cancel import check_cancelled
from core.logging import LogTags, log_debug, log_info, log_warning
from models.overlay import OverlayItem
from models.asset_upload import AssetUploadRecord
from models.setting import get_setting_value
from services import tmdb
from services.poster_borders import border_note, match_key
from services.plex_bundles import is_plex_metadata_root, load_plex_metadata_paths, prune_plex_uploads, upload_gone
from services.server_posters import PLEX_NO_POSTER, is_image_tag, poster_key, stable_poster_key, upload_sha
from util.image_types import IMAGE_EXTENSIONS
from util.library_configs import media_libraries_only
from util.media_server.client import create_media_server_client
from util.media_server.instances import TAGGED_IMAGE_SERVERS, instance_type
from util.posters.scanner import card_numbers, is_side_image
from util.side_by_side import WORKERS, SideBySide

from .base import CANVAS_CARD, CANVAS_POSTER, CANVAS_SIZES, TARGET_EPISODE, ItemContext, OverlayBadge, OverlayType, canvas_of, cjk_face, is_wide, keeps_in_crop
from .config import overlay_signature
from .finales import FinaleLookup
from .lookups import Lookups
from .metadata import MetadataProvider, describe_record
from .records import AHEAD, BadgeRecords
from .registry import all_types
from .render import draws_band, join_lines, render_badges, stand_in_mark, wants_band
from .rules import Unavailable, _day
from util.media_types import LIBRARY_TYPES

ProgressCallback = Callable[[str, int, int, str], None]
MEDIA_NOTE_AFTER = 5.0   # seconds a library's file details may take before the log says how far the read is
MEDIA_NOTE_EVERY = 10.0  # and how often it says so again
_STATE_LOCK = threading.Lock()  # process-wide: two runs may flush at once (workflow + webhook)
_ARTWORK_WORDS = ("logo", "background", "backdrop", "square")  # upload records that are not posters
_SEASON_FILE = re.compile(r"^season\s*0*(\d+)$", re.I)  # SeasonNN.jpg beside the show's poster.jpg
# A badge composed on the media server's own poster (no Posterflow file) records its source as
# this prefix plus the server's reference to that poster. The image itself is never kept.
_SERVER_SOURCE = "server:"
_IMAGE_EXTS = IMAGE_EXTENSIONS
# A badged episode card is cropped to 16:9 and kept between these widths.
CARD_MIN_WIDTH, CARD_MAX_WIDTH = 1280, 1920
_JPEG_QUALITY = {CANVAS_POSTER: 92, CANVAS_CARD: 88}  # a card is shown small: 88 saves a fifth of its bytes
# An episode badged on a frame from its video is asked for a card of the server's own at every run
# for this many days after it aired, and once in FRAME_RECHECK_DAYS from then on.
FRAME_NEW_DAYS, FRAME_RECHECK_DAYS = 30, 7


_DRY_RUN_WORDS = {"applied": "to apply", "refreshed": "to refresh", "restored": "to restore"}


def done_word(count: str, dry_run: bool) -> str:
    """How a count of work done reads in a summary: "applied", or "to apply" after a dry run."""
    return _DRY_RUN_WORDS[count] if dry_run else count


def configured_instances(db: Session) -> List[Dict[str, Any]]:
    """The media servers that are set up: name, url, key and type each."""
    raw = get_setting_value(db, "plex_instances")
    try:
        parsed = json.loads(raw) if raw else []
    except (json.JSONDecodeError, TypeError):
        return []
    out = []
    for inst in parsed if isinstance(parsed, list) else []:
        if not isinstance(inst, dict):
            continue
        name, url, key = (str(inst.get(k) or "").strip() for k in ("name", "url", "api_key"))
        if name and url and key:
            out.append({"name": name, "url": url, "api_key": key, "type": instance_type(inst)})
    return out


def configured_libraries(db: Session) -> List[Dict[str, Any]]:
    """Each media server's movie and show libraries, as the settings hold them."""
    raw = get_setting_value(db, "plex_library_config")
    try:
        parsed = json.loads(raw) if raw else []
    except (json.JSONDecodeError, TypeError):
        return []
    return media_libraries_only(parsed) if isinstance(parsed, list) else []


def badged_count(db: Session) -> int:
    """How many items carry a badge, counted in the table without building an engine."""
    try:
        return db.query(OverlayItem).count()
    except SQLAlchemyError as exc:
        db.rollback()
        log_warning(LogTags.OVERLAYS, f"Could not read the overlay state: {exc}")
        return 0


class ServerOverlayEngine:
    """One engine per run or per upload job. `run()` covers the selected libraries;
    `compose_for_upload()` / `record_upload()` wrap one upload. Call `flush()` when done."""

    # Items of a run handled at once: the waits on the media server and the drawing overlap, the logic takes turns
    RUN_WORKERS = WORKERS

    def __init__(
        self,
        db: Session,
        config: Dict[str, Any],
        *,
        metadata: Optional[MetadataProvider] = None,
        instances: Optional[List[Dict[str, Any]]] = None,
        library_configs: Optional[List[Dict[str, Any]]] = None,
        client_factory: Optional[Callable[[Dict[str, Any]], Any]] = None,
        sources: Optional[Dict[Tuple[str, str], str]] = None,
    ) -> None:
        self.db = db
        self.config = config
        self.active: List[Tuple[OverlayType, Dict[str, Any]]] = [
            (otype, config["types"][key])
            for key, otype in all_types().items()
            if config["types"].get(key, {}).get("enabled")
        ]
        switched_on = [(cfg, self._needs_of(otype, cfg)) for otype, tcfg in self.active for cfg in self._type_configs(tcfg)]
        needs = [n for _cfg, n in switched_on]
        self._needs_tmdb = any("tmdb" in n for n in needs)
        # Resolution / audio badges read the items' media files: only the libraries one of these overlays covers are asked for them.
        self._media_overlays = [cfg for cfg, n in switched_on if "media" in n]
        self._links_used = any(o.get("borders") for _otype, tcfg in self.active for o in self._type_configs(tcfg))  # an overlay is linked to a holiday or border rule
        self._bands_used = any(wants_band(o.get("placement") or {})
                               for _otype, tcfg in self.active for o in self._type_configs(tcfg, CANVAS_POSTER))  # a poster overlay draws the edge band
        self._media: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}  # (instance, item id) → its media files, once looked up
        self._media_unread: Set[Tuple[str, str]] = set()  # items whose media files the server did not give: what they would badge is unknown
        # (instance, library key) → (its media files by item id, whether the listing was cut short): libraries read up front (see preload_media)
        self._listed: Dict[Tuple[str, str], Tuple[Dict[str, List[Dict[str, Any]]], bool]] = {}
        self._media_warned: Set[str] = set()  # servers already warned about for an item's media read
        self.metadata = metadata or MetadataProvider(tmdb.saved_key(db) if self._needs_tmdb else "", db=db,
                                                     finales=FinaleLookup.from_db(db) if self._needs_tmdb else None,
                                                     providers=any("providers" in n for n in needs),
                                                     keywords=any("keywords" in n for n in needs),
                                                     details=any("details" in n for n in needs),
                                                     show_keywords=any("show_keywords" in n for n in needs),
                                                     names=any("episode_names" in n for n in needs))
        # What custom overlays' conditions ask the server, the Arrs and lists.
        self.lookups = Lookups(db, server_names=lambda: [inst["name"] for inst in self.instances()])
        self._instances = instances
        self._library_configs = library_configs
        self._client_factory = client_factory or (lambda inst: create_media_server_client(inst))
        self._sources = sources  # tests: {(instance name, item id): poster file}; else the upload records
        self.server_sources = bool(config.get("badge_server_posters"))  # badge items without a Posterflow file too
        self.server_cards = bool(config.get("badge_server_cards"))  # the same switch for episodes without a card file
        self.video_frames = bool(config.get("badge_video_frames", True))  # and for an episode whose only card is a frame from the video
        self.prune_plex = bool(config.get("prune_plex_uploads", True))  # tidy Plex bundles after each badge
        self._selected: Optional[Dict[str, List[Dict[str, Any]]]] = None
        self._source_index: Optional[Dict[Tuple[str, str], str]] = None
        self._card_index: Dict[Tuple[str, str], str] = {}  # (server id, episode id) → the card file uploaded to it
        self._sha_cache: Dict[str, Tuple[float, int, str]] = {}
        self._pending: Dict[str, Optional[Dict[str, Any]]] = {}  # uploads in flight, by item key
        self.off_turn: Callable[[], Any] = nullcontext  # a run's or the uploader's: lets its other items carry on meanwhile
        self._lock = threading.Lock()
        self._state: Dict[str, Any] = {"items": BadgeRecords(db)}  # every badged item, keyed "<instance>|<item id>"
        self._upserts: Dict[str, Dict[str, Any]] = {}
        self._deletes: Set[str] = set()
        self._overlay_hashes: Dict[int, str] = {}  # id(overlay definition) → overlay_signature, computed once
        self.stats: Dict[str, Any] = {
            "applied": 0, "refreshed": 0, "restored": 0, "current": 0,
            "no_badge": 0, "no_data": 0, "no_poster": 0, "failed": 0, "unanswered": 0, "by_state": {}, "uploads_by_instance": {},
            "server_sourced": 0,
            "plex_pruned": 0, "plex_freed_bytes": 0, "plex_shared": 0, "reuploaded": 0,
        }
        self._looked_at: Set[Tuple[str, str]] = set()  # badge_on_server: the items this job has looked at
        self._plex_path_warned: Set[str] = set()
        self.plex_metadata_paths: Dict[str, str] = load_plex_metadata_paths(db)
        self._plex_prune_roots: Dict[str, Optional[str]] = {}  # per server: the Metadata folder to prune under, None = leave bundles alone this run
        self._no_data_examples: List[str] = []
        self._summary_logged = False
        self.dry_run = False  # set by a dry pass: the counts are then what a real one would do
        self.lost_on_server: Set[str] = set()  # items whose badged poster the server no longer shows this run

    # ── configuration ──────────────────────────────────────────────────────
    def instances(self) -> List[Dict[str, Any]]:
        if self._instances is not None:
            return self._instances
        return configured_instances(self.db)

    def library_configs(self) -> List[Dict[str, Any]]:
        if self._library_configs is not None:
            return self._library_configs
        return configured_libraries(self.db)

    def selected_libraries(self) -> Dict[str, List[Dict[str, Any]]]:
        """{instance name: [library dicts]} — every enabled movie/show library when
        `all_libraries` is on, otherwise only the config's `libraries` ("instance:key")."""
        all_libraries = bool(self.config.get("all_libraries", True))
        wanted = set(self.config.get("libraries") or [])
        names = {inst["name"] for inst in self.instances()}
        out: Dict[str, List[Dict[str, Any]]] = {}
        for cfg in self.library_configs():
            name = str(cfg.get("instance_name") or "").strip()
            if name not in names:
                continue
            libs = []
            for lib in cfg.get("libraries") or []:
                if not isinstance(lib, dict) or not lib.get("enabled"):
                    continue
                if str(lib.get("type")) not in LIBRARY_TYPES:
                    continue
                if all_libraries or f"{name}:{lib.get('key')}" in wanted:
                    libs.append(lib)
            if libs:
                out[name] = libs
        return out

    # ── logging helpers ────────────────────────────────────────────────────
    @staticmethod
    def _label(ctx: ItemContext) -> str:
        base = f"{ctx.title} ({ctx.year})" if ctx.year else ctx.title
        if ctx.is_episode:
            # An episode the server gives no number goes by its own title.
            base += (f" · S{ctx.season_number or 0:02}E{ctx.episode_number:02}" if ctx.episode_number is not None
                     else f" · {ctx.episode_title or 'unnumbered episode'}")
        elif ctx.is_season:
            base += " · Specials" if ctx.season_number == 0 else f" · Season {ctx.season_number}"
        return base

    @staticmethod
    def _noun(item: Any) -> str:
        """What an item's image is called: an episode has a card, everything else a poster."""
        return "card" if getattr(item, "item_type", "") == "episode" else "poster"

    # A badge's line of a signature: "<type>:<key>|<text>|<back color>|<font color>", then whatever else it carries.
    _BADGE_LINE = re.compile(r"[^|]*\|(.*)\|(?:#[0-9A-Fa-f]{6,8})?\|(?:#[0-9A-Fa-f]{6,8})?(?:\|.*)?")

    @classmethod
    def _texts(cls, sig: str) -> str:
        """The badges' texts, for the logs. A text may hold a "|" of its own: it ends where the two colors start."""
        lines = [(p, cls._BADGE_LINE.fullmatch(p)) for p in sig.split("\n") if "|" in p]
        return ", ".join(found.group(1) if found else p.split("|")[1] for p, found in lines) or "—"

    @staticmethod
    def _log_item(message: str) -> None:
        """Per-item outcomes are debug: INFO carries the run's shape and totals only."""
        log_debug(LogTags.OVERLAYS, message)

    _COUNTED = ("applied", "refreshed", "restored", "current", "no_badge", "no_data", "no_poster", "failed", "unanswered")
    _WORK = ("applied", "refreshed", "restored", "failed")  # the counts of a look that did something

    def _snapshot(self) -> Dict[str, int]:
        return {k: self.stats[k] for k in self._COUNTED}

    _COUNT_NAMES = {"unanswered": "left as they are", "no_poster": "with no image to badge"}  # how a count reads in a library's line, where its key says little

    def _count_name(self, count: str) -> str:
        if count in _DRY_RUN_WORDS:
            return done_word(count, self.dry_run)
        return self._COUNT_NAMES.get(count, count.replace("_", " "))

    def _delta_text(self, before: Dict[str, int]) -> str:
        parts = [f"{self.stats[k] - before[k]} {self._count_name(k)}" for k in self._COUNTED if self.stats[k] - before[k]]
        return ", ".join(parts) or "nothing to do"

    def log_summary(self) -> None:
        if self._summary_logged:
            return
        self._summary_logged = True
        s = self.stats
        self.metadata.log_stats()
        if not any(s[k] for k in self._COUNTED):
            return
        cards = ("" if not self.badges_cards() else " or a card to badge" if self.server_cards else " or a Posterflow card")
        log_info(
            LogTags.OVERLAYS,
            f"Overlays{' (dry run)' if self.dry_run else ''}: {s['applied']} {self._count_name('applied')}, "
            f"{s['refreshed']} {self._count_name('refreshed')}, {s['restored']} {self._count_name('restored')} to the clean poster, "
            f"{s['current']} already current; {s['no_badge']} item(s) with no badge by rule, {s['no_data']} without TMDB data, "
            f"{s['no_poster']} without a {'poster to badge' if self.server_sources else 'Posterflow poster'}{cards}, {s['failed']} failed",
        )
        if s["unanswered"]:
            log_warning(LogTags.OVERLAYS, f"{s['unanswered']} item(s) left as they are: a source their badges read did not answer (see the warnings above)")
        if s["server_sourced"]:
            log_info(LogTags.OVERLAYS, f"Badged on the media server's own poster (no Posterflow poster): {s['server_sourced']} item(s)")
        if s["by_state"]:
            by_state = ", ".join(f"{k} {v}" for k, v in sorted(s["by_state"].items(), key=lambda kv: -kv[1]))
            log_info(LogTags.OVERLAYS, f"Badges on the server after {'a real' if self.dry_run else 'this'} run: {by_state}")
        if s["plex_pruned"]:
            log_info(LogTags.OVERLAYS, f"Plex bundles: removed {s['plex_pruned']} superseded upload(s), freed {s['plex_freed_bytes'] / 1024 / 1024:.1f} MB")
        if s["plex_shared"]:
            log_info(LogTags.OVERLAYS, f"Plex bundles: {s['plex_shared']} item(s) left as they are — Plex could not say if a copy of the title in another library "
                                       f"shares the bundle, or what that copy shows")
        if s["reuploaded"]:
            log_info(LogTags.OVERLAYS, f"Uploaded {s['reuploaded']} badge(s) again that Plex showed no poster for (none selected, or the file gone from its bundle)")
        if self._no_data_examples:
            more = s["no_data"] - len(self._no_data_examples)
            log_warning(
                LogTags.OVERLAYS,
                "No TMDB data for: " + ", ".join(self._no_data_examples) + (f" (+{more} more)" if more > 0 else "")
                + " — the server item has no usable ids, or the TMDB key is missing",
            )

    # ── state ──────────────────────────────────────────────────────────────
    def badged_count(self) -> int:
        return len(self._state["items"])

    def forget(self, instance_name: str, item_id: str) -> None:
        """Drop an item's badge record (its poster was reset by a tool)."""
        key = f"{instance_name}|{item_id}"
        if key in self._state["items"]:
            self._drop_entry(key)

    def forget_gone(self, instance_name: str, lib_key: str, items: List[Any], *, collections: bool = False, episodes: bool = False) -> int:
        """Drop the badge records of items no longer in a library, given everything it lists
        now: deleted on the server, or added again under a new id (a renamed folder does that).
        Collection and episode records only when the listing holds those too."""
        seen = {f"{instance_name}|{item.item_id}" for item in items}
        libraries = {lib_key} | {self._library_of(item, lib_key) for item in items}
        gone = [k for k, (name, library, kind) in list(self._state["items"].known().items())
                if name == instance_name and library in libraries and k not in seen
                and (collections or kind != "collection") and (episodes or kind != "episode")]
        for k in gone:
            self._drop_entry(k)
        return len(gone)

    def tracks(self, instance_name: str, item_id: Any) -> bool:
        """Does a badge record exist for this item? Then the engine verifies its server poster
        itself (see badge_stale) and the uploader need not."""
        return f"{instance_name}|{item_id}" in self._state["items"]

    def _set_entry(self, key: str, entry: Dict[str, Any]) -> None:
        with self._lock:
            self._state["items"][key] = entry
            self._upserts[key] = entry
            self._deletes.discard(key)

    def _drop_entry(self, key: str) -> None:
        with self._lock:
            self._state["items"].pop(key, None)
            self._upserts.pop(key, None)
            self._deletes.add(key)

    def _commit_state(self) -> None:
        """Write the items this engine touched to the overlay_items table: only those, so a
        webhook upload finishing mid-workflow can't wipe the other's work."""
        with _STATE_LOCK, self._lock:
            if not self._upserts and not self._deletes:
                return
            try:
                for key in self._deletes:
                    name, _, item_id = key.partition("|")
                    self.db.query(OverlayItem).filter_by(instance=name, item_id=item_id).delete()
                for key, entry in self._upserts.items():
                    name, _, item_id = key.partition("|")
                    row = self.db.query(OverlayItem).filter_by(instance=name, item_id=item_id).one_or_none()
                    if row is None:
                        row = OverlayItem(instance=name, item_id=item_id)
                        self.db.add(row)
                    row.apply(entry)
                self.db.commit()
                self._state["items"].saved([*self._deletes, *self._upserts])
            except SQLAlchemyError as exc:
                self.db.rollback()
                log_warning(LogTags.OVERLAYS, f"Could not write the overlay state: {exc}")
            self._upserts, self._deletes = {}, set()  # what was not written stays this job's own view

    def flush(self) -> None:
        self.metadata.flush()
        self._commit_state()

    # ── sources: Posterflow's poster file for a server item ────────────────
    def _upload_index(self) -> Dict[Tuple[str, str], str]:
        """(server id, item id) → the poster file the uploader last pushed there, from its records.
        The same read fills `_card_index` with the episode cards it pushed."""
        if self._source_index is None:
            index: Dict[Tuple[str, str], str] = {}
            cards: Dict[Tuple[str, str], str] = {}
            try:
                for rec in self.db.query(AssetUploadRecord):
                    name = os.path.basename(str(rec.file_path or ""))
                    stem = os.path.splitext(name)[0].lower()
                    # Season files are recorded under the SHOW's id; they are found from the show's folder instead.
                    if stem.startswith(_ARTWORK_WORDS) or _SEASON_FILE.match(stem):
                        continue
                    # A card is only ever an episode's file; a background is nobody's poster.
                    is_card = card_numbers(name) is not None
                    if not is_card and is_side_image(name, os.path.basename(os.path.dirname(str(rec.file_path)))):
                        continue
                    d = rec.to_dict()
                    keys = [str(k) for k in d.get("uploaded_to_rating_keys", [])]
                    servers = {str(lk).split(":", 1)[0] for lk in d.get("uploaded_to_library_keys", []) if ":" in str(lk)} or {""}
                    for sid in servers:
                        for rk in keys:
                            (cards if is_card else index)[(sid, rk)] = str(rec.file_path)
            except SQLAlchemyError as exc:
                self.db.rollback()
                log_warning(LogTags.OVERLAYS, f"Could not read the upload records: {exc}")
            self._source_index, self._card_index = index, cards
        return self._source_index

    def source_for(self, client: Any, item: Any, parent: Any = None) -> Optional[str]:
        """The clean poster file Posterflow placed for this item, or None when it has none. A
        season's file is SeasonNN.<ext> in its show's folder. An episode's is the card the
        uploader sent to it: a card file that was never uploaded is not one."""
        item_id = str(item.item_id)
        if self._sources is not None:
            path = self._sources.get((str(getattr(client, "instance_name", "") or ""), item_id))
            return path if path and os.path.isfile(path) else None
        index = self._upload_index()
        if item.item_type == "episode":
            index = self._card_index
        elif item.item_type == "season":
            if parent is None or item.index is None:
                return None
            show_file = self.source_for(client, parent)
            if not show_file:
                return None
            return self._season_file(os.path.dirname(show_file), int(item.index))
        path = index.get((str(getattr(client, "server_id", "") or ""), item_id)) or index.get(("", item_id))
        return path if path and os.path.isfile(path) else None

    @staticmethod
    def _season_file(folder: str, number: int) -> Optional[str]:
        for name in (f"Season{number:02d}", f"Season{number}"):
            for ext in _IMAGE_EXTS:
                path = os.path.join(folder, name + ext)
                if os.path.isfile(path):
                    return path
        try:
            for entry in os.listdir(folder):
                stem, ext = os.path.splitext(entry)
                m = _SEASON_FILE.match(stem)
                if m and int(m.group(1)) == number and ext.lower() in _IMAGE_EXTS:
                    return os.path.join(folder, entry)
        except OSError:
            pass
        return None

    def _sha1_of(self, path: str) -> str:
        try:
            st = os.stat(path)
        except OSError:
            return ""
        cached = self._sha_cache.get(path)
        if cached and cached[0] == st.st_mtime and cached[1] == st.st_size:
            return cached[2]
        with open(path, "rb") as f:
            digest = hashlib.sha1(f.read()).hexdigest()
        self._sha_cache[path] = (st.st_mtime, st.st_size, digest)
        return digest

    @staticmethod
    def _library_of(item: Any, fallback: str = "") -> str:
        return str(item.library_key or "").split(":", 1)[-1] or fallback

    def _library_selected(self, instance_name: str, item: Any, parent: Any = None) -> bool:
        """Is the item's library among the ones overlays cover? Library keys are compared by
        their last segment: items carry "/library/sections/N", the config keeps "N" (Plex) or
        the library's GUID (Jellyfin)."""
        if self._selected is None:
            self._selected = self.selected_libraries()
        mine = (self._library_of(item) or (self._library_of(parent) if parent is not None else "")).rsplit("/", 1)[-1]
        return bool(mine) and any(str(lib.get("key", "")).rsplit("/", 1)[-1] == mine for lib in self._selected.get(instance_name, []))

    # ── resolution (shared with the preview) ───────────────────────────────
    @staticmethod
    def _type_configs(tcfg: Dict[str, Any], canvas: Optional[str] = None) -> List[Dict[str, Any]]:
        """Every switched-on overlay of the type (each with its own placement/options), or only
        the ones that badge one canvas."""
        return [o for o in (tcfg.get("overlays") or []) if o.get("enabled", True) and (canvas is None or canvas_of(o) == canvas)]

    @staticmethod
    def _needs_of(otype: OverlayType, overlay: Dict[str, Any]) -> tuple:
        """What one overlay needs the engine to fetch: a card overlay may need less."""
        return otype.card_needs(overlay["options"]) if canvas_of(overlay) == CANVAS_CARD else otype.needs_for(overlay["options"])

    def _reads_media(self, instance_name: str, lib_key: str, canvas: str) -> bool:
        """Does an overlay that reads media files cover the library, on its posters or on its
        cards? One naming the library, or one set to all libraries."""
        key = str(lib_key or "").rsplit("/", 1)[-1]
        return any(canvas_of(o) == canvas and (o.get("all_libraries") or self._names_library(o, instance_name, key)) for o in self._media_overlays)

    @staticmethod
    def _linked_to(overlay: Dict[str, Any], border: str) -> bool:
        """Is the overlay linked to the holiday or border rule a poster's border came from?"""
        wanted = match_key(border)
        return bool(wanted) and any(match_key(b) == wanted for b in overlay.get("borders") or [])

    @staticmethod
    def _names_library(overlay: Dict[str, Any], instance: str, key: str) -> bool:
        return bool(instance and key) and any(
            str(lib).partition(":")[0] == instance and str(lib).partition(":")[2].rsplit("/", 1)[-1] == key for lib in overlay.get("libraries") or [])

    @staticmethod
    def _overlay_for(tcfg: Dict[str, Any], library_id: str, border: str = "", canvas: str = CANVAS_POSTER) -> Optional[Dict[str, Any]]:
        """The type's overlay for an item: the one naming the item's library, else the first set
        to all libraries; None when neither exists. The overlays linked to the border its poster
        got are asked first, then the ones with no link. Only overlays of the item's canvas are
        asked. Library keys compare by their last segment (see _library_selected)."""
        instance, _, key = (library_id or "").partition(":")
        key = key.rsplit("/", 1)[-1]
        overlays = ServerOverlayEngine._type_configs(tcfg, canvas)  # an overlay switched off is as good as absent
        linked = [o for o in overlays if ServerOverlayEngine._linked_to(o, border)]
        for pool in (linked, [o for o in overlays if not o.get("borders")]):
            named = next((o for o in pool if not o.get("all_libraries") and ServerOverlayEngine._names_library(o, instance, key)), None)
            one = named or next((o for o in pool if o.get("all_libraries")), None)
            if one is not None:
                return one
        return None

    @staticmethod
    def _overlays_for(otype: OverlayType, tcfg: Dict[str, Any], library_id: str, border: str = "", canvas: str = CANVAS_POSTER) -> List[Dict[str, Any]]:
        """The type's overlays an item draws: one (see _overlay_for), or for a `multi` type every
        one set to all libraries or naming the item's library, a linked one only on a poster
        with a border it is linked to."""
        if not otype.multi:
            one = ServerOverlayEngine._overlay_for(tcfg, library_id, border, canvas)
            return [one] if one is not None else []
        instance, _, key = (library_id or "").partition(":")
        key = key.rsplit("/", 1)[-1]
        return [o for o in ServerOverlayEngine._type_configs(tcfg, canvas)
                if (not o.get("borders") or ServerOverlayEngine._linked_to(o, border))
                and (o.get("all_libraries") or ServerOverlayEngine._names_library(o, instance, key))]

    def _resolve(self, ctx: ItemContext) -> Tuple[List[Tuple[OverlayType, OverlayBadge, Dict[str, Any]]], bool, bool, Dict[str, Any]]:
        """(badges, had_data, applicable, meta). `meta["unanswered"]` names a source a custom
        overlay's conditions asked that did not answer: its badge is then unknown."""
        out: List[Tuple[OverlayType, OverlayBadge, Dict[str, Any]]] = []
        relevant = [(otype, cfg) for otype, tcfg in self.active if ctx.target in otype.targets
                    for cfg in self._overlays_for(otype, tcfg, ctx.library_id, ctx.border, ctx.canvas)]
        if not relevant:
            return out, True, False, {}
        meta: Dict[str, Any] = {}
        had_data = True
        if any("tmdb" in self._needs_of(otype, cfg) for otype, cfg in relevant):  # media-only overlays ask TMDB nothing
            meta = self.metadata.for_item(ctx)
            had_data = bool(meta)
        groups: Dict[Tuple[str, str], int] = {}  # a group → where its badge sits in `out`
        media_unread = tuple(ctx.rel_path.split("|", 1)) in self._media_unread
        for otype, cfg in relevant:
            if media_unread and "media" in self._needs_of(otype, cfg):  # read from no files, it would say "no badge"
                meta = {**meta, "unanswered": "the media server did not give its media details"}
                continue
            try:
                badge = otype.resolve(ctx, cfg["options"], meta)
            except Unavailable as exc:
                meta = {**meta, "unanswered": str(exc)}
                continue
            except Exception as exc:
                log_warning(LogTags.OVERLAYS, f"{otype.label} overlay failed for {self._label(ctx)}: {exc}")
                continue
            if badge is None:
                continue
            crop = int(getattr(ctx.client, "card_crop", 0) or 0) if ctx.canvas == CANVAS_CARD else 0
            if crop and keeps_in_crop(cfg):  # the server shows only the card's middle: the badge is drawn inside that, unless its overlay says to leave it
                badge = replace(badge, side_crop=crop)
            if not (badge.cjk and badge.cjk[0]) and any(is_wide(ch) for ch in badge.text or ""):
                face = self._library_face(ctx)  # Chinese, Japanese or Korean text: written the way the library's language writes it
                if face:
                    badge = replace(badge, cjk=(face, *badge.cjk[1:]))
            if otype.multi:  # named after its overlay (and its own name, when it has one), in the logs and the totals
                name = str(cfg.get("name") or otype.label)
                name = f"{name}: {badge.key}" if badge.key else name
                badge = replace(badge, key=name, text=name if badge.image else badge.text)
            if badge.group:  # of one group the heaviest match is the one drawn, the first on a tie
                group = (otype.key, badge.group.casefold())
                at = groups.get(group)
                if at is not None:
                    if badge.weight > out[at][1].weight:
                        out[at] = (otype, badge, cfg["placement"])
                    continue
                groups[group] = len(out)
            out.append((otype, badge, cfg["placement"]))
        return out, had_data, True, meta

    @staticmethod
    def _library_face(ctx: ItemContext) -> str:
        """The face (see cjk_face) of the language the item's library is in; '' when it is none
        of Chinese, Japanese and Korean, or the server does not say."""
        try:
            return cjk_face(ctx.client.library_language(ctx.library_key)) if ctx.client is not None else ""
        except Exception:
            return ""

    @staticmethod
    def _badge_lines(sig: str) -> List[str]:
        """The badge lines of a signature, without the settings lines."""
        return [line for line in (sig or "").split("\n") if line and not line.startswith("cfg:")]

    def _signature(self, ctx: ItemContext, resolved: List[Tuple[OverlayType, OverlayBadge, Dict[str, Any]]]) -> str:
        """What was drawn, and the settings it was drawn with: one line per badge, then one
        "cfg:<type>:<hash>" line per badge for the overlay definition that produced it. A settings
        edit changes the lines of every item it touches, so any run or upload sees it per item.
        An edge band on a poster with a rounded border adds "cfg:border:<width>:<radius>"."""
        lines = [f"{otype.key}:{badge.signature}{stand_in_mark(badge, placement)}" for otype, badge, placement in resolved]
        for otype, _badge, placement in resolved:
            tcfg = next((t for o, t in self.active if o.key == otype.key), None)
            # The overlay that drew the badge is the one whose placement it carries.
            overlay = next((o for o in self._type_configs(tcfg) if o.get("placement") is placement), None) if tcfg else None
            if overlay is None and tcfg:
                overlay = self._overlay_for(tcfg, ctx.library_id, ctx.border, ctx.canvas)
            if overlay is not None:
                lines.append(f"cfg:{otype.key}:{self._overlay_hashes.setdefault(id(overlay), overlay_signature(overlay))}")
        if ctx.rounded_border[1] > 0 and draws_band([(badge, placement) for _otype, badge, placement in resolved]):
            lines.append("cfg:border:%d:%d" % ctx.rounded_border)
        return "\n".join(lines)

    def _count_states(self, resolved: List[Tuple[OverlayType, OverlayBadge, Dict[str, Any]]], step: int = 1) -> None:
        for _otype, badge, _pl in resolved:
            state = badge.key.upper().replace("_", " ")
            count = self.stats["by_state"].get(state, 0) + step
            if count > 0:
                self.stats["by_state"][state] = count
            else:
                self.stats["by_state"].pop(state, None)

    @staticmethod
    def _server_ref(entry: Dict[str, Any]) -> Optional[str]:
        """The server's reference to the poster an entry was composed on; None for a file source."""
        source = str((entry or {}).get("source_path") or "")
        return source[len(_SERVER_SOURCE):] if source.startswith(_SERVER_SOURCE) else None

    @staticmethod
    def _video_frame(client: Any, ref: Optional[str]) -> bool:
        """Is the image a badge was composed on a frame the server cut from the video?"""
        check = getattr(client, "is_video_frame", None)
        return bool(ref) and callable(check) and bool(check(ref))

    @staticmethod
    def _frame_ask_due(ctx: ItemContext, entry: Dict[str, Any]) -> bool:
        """Is the server asked now for a card of its own, for an episode badged on a frame? At
        every run while the episode is new or has no air date, then once in FRAME_RECHECK_DAYS."""
        today, aired, asked = today_in_app_tz(), _day(ctx.release_date), _day(entry.get("frame_asked"))
        if aired is None or (today - aired).days <= FRAME_NEW_DAYS or asked is None:
            return True
        return not 0 <= (today - asked).days < FRAME_RECHECK_DAYS

    @staticmethod
    def _fetch_server_poster(client: Any, item: Any, ref: str, frame: bool = False) -> Optional[Tuple[str, bytes]]:
        """The media server's own clean poster for the item, (reference, bytes); None when it has
        none. With `frame`, an item with nothing else gives the frame cut from its video."""
        fetch = getattr(client, "server_poster", None)
        if not callable(fetch):
            return None
        try:
            got = fetch(item, ref, frame)
        except Exception as exc:
            log_debug(LogTags.OVERLAYS, f"Could not fetch the server's own poster for {item.title}: {exc}")
            return None
        return (str(got[0]), bytes(got[1])) if got and got[1] else None

    # ── compose and upload ─────────────────────────────────────────────────
    @staticmethod
    def card_base(img: Image.Image) -> Image.Image:
        """An episode card as it is badged: cropped to 16:9 around its middle (the shape the
        servers show a card in), between CARD_MIN_WIDTH and CARD_MAX_WIDTH wide."""
        ref_w, ref_h = CANVAS_SIZES[CANVAS_CARD]
        width = max(CARD_MIN_WIDTH, min(CARD_MAX_WIDTH, img.width))
        size = (width, round(width * ref_h / ref_w))
        return img if img.size == size else ImageOps.fit(img, size, Image.LANCZOS)

    @staticmethod
    def _compose_bytes(source: Any, resolved: List[Tuple[OverlayType, OverlayBadge, Dict[str, Any]]], canvas: str = CANVAS_POSTER,
                       border: Tuple[int, int] = (0, 0)) -> Tuple[bytes, str]:
        """`source` is a poster file path, or the bytes of the media server's own poster.
        `border` is the poster file's rounded border (ItemContext.rounded_border)."""
        with Image.open(io.BytesIO(source) if isinstance(source, (bytes, bytearray)) else source) as img:
            if canvas == CANVAS_CARD:
                img.draft("RGB", CANVAS_SIZES[CANVAS_CARD])  # a JPEG twice a card's size or more is decoded smaller
            img.load()
        out = img if img.mode == "RGB" else img.convert("RGB")  # the decoded picture is the canvas: no second copy of it
        if canvas == CANVAS_CARD:
            out = ServerOverlayEngine.card_base(out)
        layers = join_lines([(otype.key, badge, placement) for otype, badge, placement in resolved])  # badges that share a line become one
        out, _rects = render_badges(out, [(badge, placement) for _key, badge, placement in layers], CANVAS_SIZES[canvas][0], border, in_place=True)  # the edge band once, then every badge
        buf = io.BytesIO()
        out.save(buf, format="JPEG", quality=_JPEG_QUALITY[canvas])
        data = buf.getvalue()
        return data, hashlib.sha1(data).hexdigest()

    def _upload_file(self, client: Any, item: Any, path: str) -> None:
        with self.off_turn():
            sent = client.upload_image(item, "poster", path)
        if not sent:
            raise RuntimeError("the server rejected the poster upload")
        name = str(getattr(client, "instance_name", "") or "")
        self.stats["uploads_by_instance"][name] = self.stats["uploads_by_instance"].get(name, 0) + 1

    def _upload_bytes(self, client: Any, item: Any, data: bytes) -> None:
        fd, tmp_path = tempfile.mkstemp(suffix=".jpg")
        os.close(fd)
        try:
            with open(tmp_path, "wb") as f:
                f.write(data)
            self._upload_file(client, item, tmp_path)
        finally:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)

    def _plex_prune_root(self, instance_name: str) -> Optional[str]:
        """The Metadata folder bundles are pruned under for this server, decided once per run:
        None when the switch is off, no folder is set, the folder is not a Metadata folder, or
        a delete already failed, so no bundle folder is looked at after that."""
        if instance_name in self._plex_prune_roots:
            return self._plex_prune_roots[instance_name]
        root = self.plex_metadata_paths.get(instance_name) if self.prune_plex else None
        if root and not is_plex_metadata_root(root):
            log_warning(LogTags.OVERLAYS, f"{instance_name}: {root} is not a Plex Metadata folder (no Movies or TV Shows folder inside) — "
                                          f"its bundles are left alone this run; check the folder on the Tools page")
            root = None
        self._plex_prune_roots[instance_name] = root
        return root

    def _upload_lost(self, instance_name: str, item: Any, parent: Any, sha: str) -> bool:
        """Is our badged poster gone from the item's Plex bundle (deleted on disk), so the server
        shows no poster? Only told when the server's Metadata folder is set and the bundle is there."""
        root = self.plex_metadata_paths.get(instance_name)
        return bool(root) and is_plex_metadata_root(root) and upload_gone(root, item, parent, sha)

    def _prune_plex_uploads(self, instance_name: str, client: Any, item: Any, parent: Any, keep: Optional[Set[str]], label: str) -> None:
        """Tidy the item's Plex bundle after a change, keeping the poster on the server now.
        Needs the instance's Metadata folder (Tools page); a wrong path deletes nothing. A bundle
        another library's copy of the title also uses keeps what that copy shows too."""
        root = self._plex_prune_root(instance_name)
        if not root or client is None:
            return
        result = prune_plex_uploads(root, item, parent, keep, client=client)
        if result.shared:
            self.stats["plex_shared"] += 1
            return
        if result.error:
            self._plex_prune_roots[instance_name] = None  # no more folders are tried this run
            log_warning(LogTags.OVERLAYS, f"{instance_name}: {result.error} — Posterflow (uid {os.getuid()}) cannot delete in the Plex bundle folders; "
                                          f"its bundles are left alone this run (give it the Plex user's group: PGID or EXTRA_GROUPS)")
            return
        if result.missing:
            if instance_name not in self._plex_path_warned:
                self._plex_path_warned.add(instance_name)
                log_warning(LogTags.OVERLAYS, f"{instance_name}: no upload bundle found for {label} under the Plex metadata path "
                                              f"({root}) — check the path on the Tools page; nothing was pruned")
            return
        if result.removed:
            self.stats["plex_pruned"] += result.removed
            self.stats["plex_freed_bytes"] += result.freed
            log_debug(LogTags.OVERLAYS, f"{label} | pruned {result.removed} superseded upload(s) from the Plex bundle ({result.freed / 1024 / 1024:.1f} MB)")

    def _tidy_servers(self, clients: Dict[str, Any]) -> None:
        """After uploading: ask Jellyfin to clean its image cache, where every replaced poster
        leaves resized copies behind (Plex offers no API for its old uploads)."""
        for name, count in self.stats["uploads_by_instance"].items():
            client = clients.get(name)
            if not count or client is None or getattr(client, "server_type", "") != "jellyfin":
                continue
            try:
                if client.run_scheduled_task("DeleteCacheFiles"):
                    log_info(LogTags.OVERLAYS, f"{name}: asked Jellyfin to clean its image cache after {count} upload(s)")
            except Exception as exc:
                log_debug(LogTags.OVERLAYS, f"{name}: could not start Jellyfin's cache clean: {exc}")

    # ── is the poster on the server still ours? ───────────────────────────
    def _server_poster_changed(self, key: str, item: Any, entry: Dict[str, Any], label: str, *, persist: bool) -> str:
        """Did someone replace the poster on the server since we uploaded ours ('replaced'), or
        does Plex show no poster at all ('blank')? '' when it is still ours or the server could
        not say. The listing's cheap hint decides whether to look at all; only when it moved does
        Plex get asked which poster is selected (one small request). Jellyfin's and Tofa's hint is
        the image itself."""
        hint = poster_key(item)
        recorded = str(entry.get("server_key") or "")
        if hint == recorded:
            return ""
        if not hint:
            changed = "replaced" if recorded else ""  # we had confirmed ours and now there is no image at all
        elif is_image_tag(hint):
            changed = "replaced" if recorded else ""  # a known tag that moved is a different image; none known = first look after our upload
        else:
            with self.off_turn():
                selected = stable_poster_key(item)
            if not selected:
                return ""  # the server could not tell us: leave the item alone
            changed = "blank" if selected == PLEX_NO_POSTER else "replaced" if upload_sha(selected) != entry.get("composite_sha1") else ""
        if changed:
            self.lost_on_server.add(key)
            noun = self._noun(item)
            self._log_item(f"{label} | " + (f"Plex shows no {noun} for it" if changed == "blank" else f"the {noun} on the server is no longer ours"))
            return changed
        if persist and self._state["items"].get(key) == entry:  # not when an upload recorded the item meanwhile
            self._set_entry(key, {**entry, "server_key": hint})
        return ""

    def _server_key_after_upload(self, client: Any, item: Any) -> str:
        """Jellyfin's and Tofa's image tag is new with every upload, the same bytes included:
        fetch it now so later listings tell a replaced image at a glance. Plex is confirmed on the
        next listing instead (its thumb timestamp alone can't be trusted)."""
        if getattr(client, "server_type", "") not in TAGGED_IMAGE_SERVERS:
            return ""
        try:
            with self.off_turn():
                fresh = client.get_item(item.item_id)
        except Exception:
            return ""
        return poster_key(fresh) if fresh is not None else ""

    # ── the item's context: ids, ratings, and its media files when an overlay reads them ──
    def _load_library_media(self, instance_name: str, client: Any, library_key: str, items: List[Any], label: str = "") -> None:
        """One listing per library fills in the media files of all its items: the one read up
        front when there is one, else one asked for now."""
        listed = self._listed.get((instance_name, str(library_key or "").rsplit("/", 1)[-1]))
        if listed is None:
            noun = "episodes" if any(getattr(i, "item_type", "") == "show" for i in items) else "movies"
            listed = self._read_library_media(instance_name, client, library_key, noun, label)
        if listed is None:
            return
        by_id, cut_short = listed
        for item in items:
            key = (instance_name, str(item.item_id))
            self._media[key] = by_id.get(str(item.item_id), [])
            if cut_short:
                self._media_unread.add(key)

    def _read_library_media(self, instance_name: str, client: Any, library_key: str, noun: str, label: str = "") -> Optional[Tuple[Dict[str, List[Dict[str, Any]]], bool]]:
        """A library's media files by item id, in one listing, and whether the listing was cut
        short; None when it could not be read. A big library takes a while: once the read runs
        long the log says how far it is, so it never looks stalled."""
        label = label or f"{instance_name} library {library_key}"
        started = said_at = time.monotonic()
        said = False

        def on_page(read: int) -> None:
            nonlocal said, said_at
            now = time.monotonic()
            if now - said_at >= (MEDIA_NOTE_EVERY if said else MEDIA_NOTE_AFTER):
                said, said_at = True, now
                log_info(LogTags.OVERLAYS, f"{label}: reading file details, {read:,} {noun} so far")

        failed = getattr(client, "failed_requests", 0)
        try:
            by_id = client.library_media(library_key, on_page=on_page) or {}
        except Exception as exc:
            log_warning(LogTags.OVERLAYS, f"{instance_name}: could not read the media details of library {library_key}: {exc}")
            return None
        if said:
            log_info(LogTags.OVERLAYS, f"{label}: file details read in {time.monotonic() - started:.0f}s")
        # A client that hands back what it got when a request failed (Jellyfin's): the listing is not the whole library.
        cut_short = getattr(client, "failed_requests", 0) != failed
        if cut_short:
            log_warning(LogTags.OVERLAYS, f"{instance_name}: the media details of library {library_key} did not arrive (a request failed). "
                                          "Its items are left as they are this run.")
        return by_id, cut_short

    def preload_records(self) -> None:
        """Before a full upload run: read the record of everything but the episodes in a few
        goes. The run's placed posters are checked against them, in no order the table knows."""
        records = self._state["items"]
        records.read_ahead(key for key, (_name, _library, kind) in list(records.known().items()) if kind != "episode")

    def preload_media(self) -> None:
        """Before a full upload run: read the media files of every library an overlay reads them
        for, one listing each. The run's posters then ask nothing item by item, and the pass
        that badges the rest after them uses the same listings instead of reading them again."""
        if not self._media_overlays:
            return
        instances = {inst["name"]: inst for inst in self.instances()}
        for name, libs in self.selected_libraries().items():
            wanted = [lib for lib in libs if self._reads_media(name, str(lib.get("key")), CANVAS_POSTER)
                      or (str(lib.get("type")) == "show" and self._reads_media(name, str(lib.get("key")), CANVAS_CARD))]
            client = self._client_factory(instances[name]) if wanted else None
            if client is None:
                continue  # its items are asked one by one, as without this
            client.instance_name = name
            for lib in wanted:
                key = str(lib.get("key"))
                listed = self._read_library_media(name, client, key, "episodes" if str(lib.get("type")) == "show" else "movies", f"{name} · {lib.get('title')}")
                if listed is not None:
                    self._listed[(name, key.rsplit("/", 1)[-1])] = listed

    def _context(self, instance_name: str, item: Any, parent: Any = None, client: Any = None, source: Optional[str] = None) -> ItemContext:
        """`source` is the poster file being badged: the border pass noted where its border came
        from, and its shape when its corners are rounded."""
        ctx = ItemContext.from_server_item(item, instance_name, parent)
        ctx.has_file = bool(source)
        if (self._links_used or self._bands_used) and source:
            border, shape = border_note(self.db, source)
            if self._links_used:
                ctx.border = border
            if self._bands_used and ctx.canvas == CANVAS_POSTER:
                ctx.rounded_border = shape
        if self._reads_media(instance_name, ctx.library_key, ctx.canvas):
            key = (instance_name, str(item.item_id))
            listed = self._listed.get((instance_name, ctx.library_key)) if key not in self._media else None
            if listed is not None:  # its library was read up front
                self._media[key] = listed[0].get(str(item.item_id), [])
                if listed[1]:
                    self._media_unread.add(key)
            if key not in self._media:  # outside a run (an upload): asked for this one item
                source = client or getattr(item, "client", None)
                failed = getattr(source, "failed_requests", 0)
                try:
                    self._media[key] = list(source.item_media(item) or []) if source is not None and callable(getattr(source, "item_media", None)) else []
                    unread = getattr(source, "failed_requests", 0) != failed  # an empty answer from a request that failed (Jellyfin's client)
                except Exception as exc:
                    log_debug(LogTags.OVERLAYS, f"Could not read the media details of {item.title}: {exc}")
                    self._media[key] = []
                    unread = True
                if unread:
                    self._media_unread.add(key)
                    if instance_name not in self._media_warned:
                        self._media_warned.add(instance_name)
                        log_warning(LogTags.OVERLAYS, f"{instance_name}: could not read the media details of {item.title}. "
                                                      "Items whose media details cannot be read keep the badges they have until they can.")
            ctx.media = self._media[key]
        ctx.client = client or ctx.client
        ctx.lookups = self.lookups
        ctx.metadata = self.metadata
        return ctx

    # ── the per-item decision ──────────────────────────────────────────────
    def _process(self, instance_name: str, client: Any, item: Any, *, library: str, source: Optional[str],
                 parent: Any = None, mode: str = "incremental", dry_run: bool = False) -> None:
        ctx = self._context(instance_name, item, parent, client, source)
        label = self._label(ctx)
        key = ctx.rel_path
        noun = self._noun(item)
        resolved, had_data, applicable, meta = self._resolve(ctx)
        entry = (self._state["items"].get(key) or {})
        if not applicable:
            if entry:  # overlays off (or this kind no longer targeted): give the clean poster back
                self._restore(instance_name, client, item, key, entry, label, dry_run, parent)
            return
        if meta.get("unanswered"):  # a badge of its is unknown: nothing is added or taken away
            self.stats["unanswered"] += 1
            self._log_item(f"{label} → left as it is | {meta['unanswered']}")
            return
        sig = self._signature(ctx, resolved)
        ids = ", ".join(f"{k} {v}" for k, v in (("tmdb", ctx.tmdb_id), ("tvdb", ctx.tvdb_id), ("imdb", ctx.imdb_id)) if v) or "no ids"
        # One debug line per item: "Title (Year) → BADGE | outcome | TMDB how: record".
        tmdb_part = f" | TMDB {meta['lookup']}: {describe_record(ctx.media_type, meta.get('tmdb'))}" if meta.get("lookup") else ""
        if ctx.border:
            tmdb_part = f" | poster border from {ctx.border.replace(':', ' ', 1)}{tmdb_part}"
        text = self._texts(sig)

        if not sig:
            if had_data:
                self.stats["no_badge"] += 1
                self._log_item(f"{label} → no badge | no rule matched{tmdb_part}")
            else:
                self.stats["no_data"] += 1
                if len(self._no_data_examples) < 12:
                    self._no_data_examples.append(label)
                self._log_item(f"{label} → no badge | no TMDB record ({ids}){tmdb_part}")
            if entry:
                self._restore(instance_name, client, item, key, entry, label, dry_run, parent)
            elif not dry_run and source and not ctx.is_episode and self._plex_prune_root(instance_name):
                # Never badged, but Posterflow's: its bundle may hold old uploads (Asset Upload
                # replacing posters over time). Keep just the poster Plex shows now.
                self._prune_plex_uploads(instance_name, client, item, parent, {upload_sha(stable_poster_key(item))}, label)
            return

        # No Posterflow file: with the option on, the badge is composed on the server's own poster.
        # Posters and episode cards each have their own option.
        on_server = source is None
        ref = self._server_ref(entry)
        if on_server and not (self.server_cards if ctx.is_episode else self.server_sources):
            if ref is not None:  # badged on the server's poster while the option was on: give it back
                self._restore(instance_name, client, item, key, entry, label, dry_run, parent)
                return
            self.stats["no_poster"] += 1
            self._log_item(f"{label} → {text} | no Posterflow {noun}, left alone"
                           + (" (badged by an earlier upload; its file is gone)" if entry else ""))
            return

        # A badge drawn on a frame from the video moves to the image the server has of its own
        # now. With none it stays on the frame while frames are badged; otherwise the frame goes
        # back as it was and the item waits for one.
        frames = self.video_frames and ctx.is_episode
        fetched: Optional[Tuple[str, bytes]] = None
        from_frame = on_server and self._video_frame(client, ref)
        # With frames off the badge moves or the frame goes back in this run, so the server is asked whatever the day
        if from_frame and (not frames or self._frame_ask_due(ctx, entry)):
            with self.off_turn():
                fetched = self._fetch_server_poster(client, item, "")
            if fetched is None and not frames:
                self._log_item(f"{label} | badged on a frame from the video, and {instance_name} has no {noun} of its own for it")
                self._restore(instance_name, client, item, key, entry, label, dry_run, parent)
                return
            today = today_in_app_tz().isoformat()
            if fetched is None and not dry_run and entry.get("frame_asked") != today:
                entry = {**entry, "frame_asked": today}
                self._set_entry(key, entry)

        self._count_states(resolved)
        source_sha = "" if on_server else self._sha1_of(source)
        change = self._server_poster_changed(key, item, entry, label, persist=not dry_run) if entry else ""
        replaced = change == "replaced"
        # A server poster is fetched only to draw: unchanged means the same badge on the same kind of source.
        same_source = (ref is not None and (not from_frame or fetched is None)) if on_server else entry.get("source_sha1") == source_sha
        # Plex shows no poster: none is selected, or it still points at our upload whose file is gone on disk.
        lost = change == "blank" or (bool(entry) and not replaced and self._upload_lost(instance_name, item, parent, str(entry.get("composite_sha1") or "")))
        lost_why = f"Plex showed no {noun}" if change == "blank" else f"its {noun} file was gone from the Plex bundle"
        if entry and not replaced and not lost and mode == "incremental" and entry.get("sig") == sig and same_source:
            self.stats["current"] += 1
            self._log_item(f"{label} → {text} | current{tmdb_part}")
            if not dry_run:
                self._prune_plex_uploads(instance_name, client, item, parent, {entry.get("composite_sha1", "")}, label)
            return

        if dry_run:
            if not entry:
                self.stats["applied"] += 1
                self._log_item(f"{label} → {text} | would apply ({ids}){tmdb_part}")
            elif lost:
                self.stats["refreshed"] += 1
                self._log_item(f"{label} → {text} | would upload again ({lost_why}){tmdb_part}")
            else:
                self.stats["refreshed"] += 1
                self._log_item(f"{label} → {text} | would refresh (was {self._texts(entry.get('sig') or '')}){tmdb_part}")
            return

        on_frame = False
        if on_server:
            # The poster recorded before, unless someone changed the item's poster: then the server's pick now.
            if fetched is None:
                with self.off_turn():
                    fetched = self._fetch_server_poster(client, item, "" if replaced else (ref or ""), frames)
            if fetched is None:
                self._count_states(resolved, -1)
                self.stats["no_poster"] += 1
                self._log_item(f"{label} → {text} | no Posterflow {noun} and {instance_name} has none of its own, left alone")
                return
            on_frame = self._video_frame(client, fetched[0])
            source_path, image = _SERVER_SOURCE + fetched[0], fetched[1]
            source_sha, source_name = hashlib.sha1(image).hexdigest(), "a frame from the video" if on_frame else f"{instance_name}'s own {noun}"
        else:
            source_path, image, source_name = source, source, os.path.basename(source)
        try:
            with self.off_turn():
                data, composite_sha = self._compose_bytes(image, resolved, ctx.canvas, ctx.rounded_border)
        except Exception as exc:
            self.stats["failed"] += 1
            log_warning(LogTags.OVERLAYS, f"Could not compose the badge for {label} from {source_name}: {exc}")
            return
        record = {
            "sig": sig, "source_path": source_path, "source_sha1": source_sha, "composite_sha1": composite_sha,
            "title": label, "instance": instance_name, "library": library, "item_type": item.item_type,
            "server_key": entry.get("server_key", "") if entry else "",
        }
        if on_frame:
            record["frame_asked"] = today_in_app_tz().isoformat()  # the server was just asked, and a frame is all it has
        if entry and not replaced and not lost and mode != "rebuild" and entry.get("composite_sha1") == composite_sha:
            # Same pixels as what is already on the server (a settings change that did not touch
            # this badge): no upload, no new poster entry on the server. A rebuild uploads anyway.
            self.stats["current"] += 1
            self._log_item(f"{label} → {text} | current (recomposed identically, no upload){tmdb_part}")
            self._set_entry(key, record)
            self._prune_plex_uploads(instance_name, client, item, parent, {composite_sha}, label)
            return
        try:
            self._upload_bytes(client, item, data)
        except Exception as exc:
            self.stats["failed"] += 1
            log_warning(LogTags.OVERLAYS, f"Failed to badge {label} on {instance_name}: {exc}")
            return
        if on_server:
            self.stats["server_sourced"] += 1
        if not entry:
            self.stats["applied"] += 1
            self._log_item(f"{label} → {text} | applied ({ids}; composed from {source_name}, uploaded){tmdb_part}")
        else:
            self.stats["refreshed"] += 1
            was = self._texts(entry.get("sig") or "")
            source_changed = (f"{instance_name} has a {noun} of its own now" if from_frame and not on_frame
                              else "the frame from the video changed" if from_frame
                              else f"{instance_name}'s own {noun} changed" if on_server and ref is not None
                              else f"its Posterflow {noun} is gone, so {instance_name}'s own is badged" if on_server else f"{noun} file changed")
            why = (f"{noun} replaced on the server" if replaced else lost_why if lost
                   else source_changed if entry.get("source_sha1") != source_sha else "settings changed" if was == text else f"was {was}")
            if lost:
                self.stats["reuploaded"] += 1
            if mode == "rebuild" and why == "settings changed":
                why = "rebuild"
            self._log_item(f"{label} → {text} | refreshed ({why}; recomposed, uploaded){tmdb_part}")
        record["server_key"] = self._server_key_after_upload(client, item)
        self._set_entry(key, record)
        self._prune_plex_uploads(instance_name, client, item, parent, {composite_sha}, label)

    def _restore(self, instance_name: str, client: Any, item: Any, key: str,
                 entry: Dict[str, Any], label: str, dry_run: bool, parent: Any = None) -> None:
        """Put the clean poster back and forget the badge: the Posterflow file is uploaded again,
        or, for a badge composed on the server's own poster, the server shows its own again."""
        was = self._texts(entry.get("sig") or "")
        noun = self._noun(item)
        if dry_run:
            self.stats["restored"] += 1
            self._log_item(f"{label} → clean {noun} | would restore (was {was})")
            return
        ref = self._server_ref(entry)
        if ref is not None:
            # Composed on the server's own poster: nothing of ours to upload, the server shows its own again.
            try:
                with self.off_turn():
                    ok = bool(client.restore_server_poster(item, ref))
            except Exception as exc:
                ok = False
                log_debug(LogTags.OVERLAYS, f"{label}: putting {instance_name}'s own {noun} back failed: {exc}")
            if not ok:
                self.stats["failed"] += 1
                log_warning(LogTags.OVERLAYS, f"Failed to put {instance_name}'s own {noun} back on {label}")
                return
            self.stats["restored"] += 1
            self._log_item(f"{label} → {instance_name}'s own {noun} | restored (was {was})")
            self._prune_plex_uploads(instance_name, client, item, parent, None, label)  # every upload of ours can go
            self._drop_entry(key)
            return
        source = str(entry.get("source_path") or "")
        if not source or not os.path.isfile(source):
            self.stats["failed"] += 1
            log_warning(LogTags.OVERLAYS, f"Cannot restore {label}: its {noun} file is gone ({source or 'unknown'}) — "
                                          f"upload a {noun} for it or reset the server's {noun}s; forgetting its badge")
            self._drop_entry(key)
            return
        try:
            self._upload_file(client, item, source)
        except Exception as exc:
            self.stats["failed"] += 1
            log_warning(LogTags.OVERLAYS, f"Failed to restore {label} on {instance_name}: {exc}")
            return
        self.stats["restored"] += 1
        self._log_item(f"{label} → clean {noun} | restored (was {was}; {os.path.basename(source)} uploaded)")
        self._prune_plex_uploads(instance_name, client, item, parent, {self._sha1_of(source)}, label)
        self._drop_entry(key)

    # ── at upload time: the uploader hands us the file it is about to push ──
    def compose_for_upload(self, instance_name: str, item: Any, upload_file: str, *, source_path: Optional[str] = None,
                           parent: Any = None) -> Optional[str]:
        """The composite to upload instead of `upload_file`, or None to push the file as it is.
        `source_path` is the poster file in the destination folder (what `upload_file` was made
        from, when the uploader had to convert it). Call `record_upload()` afterwards."""
        ctx = self._context(instance_name, item, parent, source=source_path or upload_file)
        key = ctx.rel_path
        label = self._label(ctx)
        self._discard_pending(key)
        if not self._library_selected(instance_name, item, parent):
            self._pending[key] = None  # a library overlays don't cover: the plain poster goes up
            return None
        resolved, had_data, applicable, _meta = self._resolve(ctx)
        sig = self._signature(ctx, resolved) if applicable else ""
        if not sig:
            if applicable and not had_data:
                self.stats["no_data"] += 1
            self._pending[key] = None  # a clean upload: any badge record goes once it is through
            return None
        source = source_path or upload_file
        try:
            with self.off_turn():
                data, composite_sha = self._compose_bytes(upload_file, resolved, ctx.canvas, ctx.rounded_border)
        except Exception as exc:
            log_warning(LogTags.OVERLAYS, f"Could not badge {label} at upload ({exc}); uploading the plain {self._noun(item)}")
            self._pending[key] = None
            return None
        fd, tmp_path = tempfile.mkstemp(suffix=".jpg")
        os.close(fd)
        with open(tmp_path, "wb") as f:
            f.write(data)
        self._pending[key] = {
            "sig": sig, "source_path": source, "source_sha1": self._sha1_of(source), "composite_sha1": composite_sha,
            "title": label, "instance": instance_name, "item_type": item.item_type, "tmp": tmp_path, "resolved": resolved,
        }
        return tmp_path

    def badges_seasons(self) -> bool:
        return self._apply_to_seasons()

    def badges_server_images(self) -> bool:
        """Overlays are on and set to badge what Posterflow has no file for: the poster or the
        episode card the server already has."""
        return bool(self.active) and (self.server_sources or self.server_cards)

    def wants_server_cards(self, show: Any) -> bool:
        """Do this show's episodes with no card file get their badge on the server's own card?"""
        name = str(getattr(getattr(show, "client", None), "instance_name", "") or "")
        return (bool(self.active) and self.server_cards and self._library_selected(name, show)
                and self.badges_cards(name, self._library_of(show).rsplit("/", 1)[-1]))

    def badge_stale(self, instance_name: str, item: Any, source_path: str, parent: Any = None) -> bool:
        """For a poster the uploader would otherwise skip (its file is unchanged): does the badge
        on the server need redoing? A status that moved on, edited settings, or a badge that no
        longer applies (then the clean poster must go back up)."""
        if not self._library_selected(instance_name, item, parent):
            return False
        entry = self._state["items"].get(f"{instance_name}|{item.item_id}")
        ctx = self._context(instance_name, item, parent, source=source_path)
        resolved, _had_data, applicable, meta = self._resolve(ctx)
        if meta.get("unanswered"):
            return False  # a badge of its is unknown: the next run decides
        sig = self._signature(ctx, resolved) if applicable else ""
        if not sig:
            return bool(entry)
        if not entry:
            return True
        key = f"{instance_name}|{item.item_id}"
        if entry.get("sig") != sig:
            # Only the settings changed, on the file the badge was made from: redo it when that
            # changes the pixels; otherwise just note the settings the badge now stands for.
            if self._badge_lines(entry.get("sig")) != self._badge_lines(sig) or entry.get("source_path") != source_path:
                return True
            try:
                _data, composite_sha = self._compose_bytes(source_path, resolved, ctx.canvas, ctx.rounded_border)
            except Exception:
                return True
            if composite_sha != entry.get("composite_sha1"):
                return True
            entry = {**entry, "sig": sig}
            self._set_entry(key, entry)
            self._commit_state()
        if self._server_ref(entry) is not None:
            return True  # badged on the server's own poster before this file existed: redo it on the file
        # Two placed folders can feed the same item (a duplicate the cleanup step removes later):
        # only the file the badge was composed from counts as "changed" when its bytes differ.
        if entry.get("source_path") == source_path and entry.get("source_sha1") != self._sha1_of(source_path):
            return True
        if self._server_poster_changed(key, item, entry, ctx and self._label(ctx), persist=True):
            return True
        self._commit_state()  # a confirmed hint is worth keeping even when nothing else changes
        return False

    def _discard_pending(self, key: str) -> None:
        pending = self._pending.pop(key, None)
        if pending and os.path.exists(pending.get("tmp", "")):
            os.remove(pending["tmp"])

    def record_upload(self, instance_name: str, item: Any, ok: bool, *, parent: Any = None) -> None:
        """After the uploader pushed what `compose_for_upload()` returned: keep the badge record
        in step with what is on the server now."""
        key = f"{instance_name}|{item.item_id}"
        if key not in self._pending:
            return
        pending = self._pending.pop(key)
        if pending and os.path.exists(pending.get("tmp", "")):
            os.remove(pending["tmp"])
        if not ok:
            return
        entry = self._state["items"].get(key)
        label = str((pending or {}).get("title") or (entry or {}).get("title") or key)
        if pending is None:
            if entry:  # the clean poster is on the server now
                self.stats["restored"] += 1
                self._log_item(f"{label} → clean poster | badge dropped (plain poster uploaded)")
                self._drop_entry(key)
                self._commit_state()
            return
        self._count_states(pending["resolved"])
        self.stats["applied" if not entry else "refreshed"] += 1
        edition = str(getattr(item, "edition_title", None) or "")
        self._log_item(f"{label} → {self._texts(pending['sig'])} | badged at upload to {instance_name}" + (f" ({edition})" if edition else ""))
        record = {k: v for k, v in pending.items() if k not in ("tmp", "resolved")}
        record["library"] = self._library_of(item)
        record["server_key"] = self._server_key_after_upload(getattr(item, "client", None), item)
        self._set_entry(key, record)
        self._prune_plex_uploads(instance_name, getattr(item, "client", None), item, parent, {pending["composite_sha1"]}, label)
        self._commit_state()

    # ── entry points ───────────────────────────────────────────────────────
    def _apply_to_seasons(self) -> bool:
        for otype, tcfg in self.active:
            if "season" in otype.targets and any(cfg["options"].get("apply_to_seasons") for cfg in self._type_configs(tcfg, CANVAS_POSTER)):
                return True
        return False

    def badges_cards(self, instance_name: str = "", lib_key: str = "") -> bool:
        """Does a switched-on card overlay cover this library (any library when none is named)?"""
        library_id = f"{instance_name}:{lib_key}" if instance_name and lib_key else ""
        for otype, tcfg in self.active:
            if TARGET_EPISODE not in otype.targets:
                continue
            if self._overlays_for(otype, tcfg, library_id, "", CANVAS_CARD) if library_id else self._type_configs(tcfg, CANVAS_CARD):
                return True
        return False

    def _each(self, items: List[Any], handle: Callable[[Any], None], *, at_once: bool) -> None:
        """Run `handle` on every item in order: one after another, or RUN_WORKERS at a time with
        the waits on the server and the drawing overlapping. A cancelled job starts no new item."""
        side = SideBySide()
        before, self.off_turn = self.off_turn, side.off_turn
        try:
            side.each(items, handle, workers=self.RUN_WORKERS if at_once else 1, name="overlay")
        finally:
            self.off_turn = before

    def restore_all(self, *, dry_run: bool = False, progress: Optional[ProgressCallback] = None,
                    job_id: Optional[int] = None) -> Dict[str, Any]:
        """Overlays are off: upload the clean poster for every badged item and forget it."""
        self.dry_run = self.dry_run or dry_run
        entries = dict(self._state["items"].items())
        if not entries:
            log_info(LogTags.OVERLAYS, "No item carries a badge — nothing to restore")
            return self.stats
        why = "Overlays are off" if not self.active else "Remove overlays requested"
        log_info(LogTags.OVERLAYS, f"{why} — uploading the clean poster for {len(entries)} badged item(s)")
        clients: Dict[str, Any] = {}
        self._restore_entries(entries, clients, dry_run=dry_run, progress=progress, job_id=job_id)
        if not dry_run:
            self._tidy_servers({k: v for k, v in clients.items() if v is not None})
        return self.stats

    def _restore_entries(self, entries: Dict[str, Dict[str, Any]], clients: Dict[str, Any], *, dry_run: bool,
                         progress: Optional[ProgressCallback], job_id: Optional[int]) -> None:
        """Put the clean poster back for these badge records and forget them. `clients` is
        filled in as servers are connected to. A record of a server that is no longer
        configured is dropped: there is nothing to put the poster back on."""
        instances = {inst["name"]: inst for inst in self.instances()}
        unconfigured: Dict[str, int] = {}
        done = 0

        def handle(record: Tuple[str, Dict[str, Any]]) -> None:
            nonlocal done
            key, entry = record
            if job_id is not None:
                check_cancelled(job_id)
            done += 1
            name, _, item_id = key.partition("|")
            label = str(entry.get("title") or key)
            if progress:
                progress("restoring", done, len(entries), f"Restoring: {label}")
            instance = instances.get(name)
            if instance is None:
                unconfigured[name] = unconfigured.get(name, 0) + 1
                if not dry_run:
                    self._drop_entry(key)
                return
            if name not in clients:
                clients[name] = self._client_factory(instance)
                if clients[name] is not None:
                    clients[name].instance_name = name
            client = clients[name]
            if client is None:
                log_warning(LogTags.OVERLAYS, f"Cannot restore {label}: {name} is unreachable")
                self.stats["failed"] += 1
                return
            with self.off_turn():
                item = client.get_item(item_id)
            if item is None:
                self._drop_entry(key)
                self._log_item(f"{label} → clean poster | forgot (no longer on {name})")
                return
            self._restore(name, client, item, key, entry, label, dry_run)

        # A title in two libraries has one bundle on Plex: a library's records go side by side, the libraries in turn
        libraries: Dict[Tuple[str, str], List[Tuple[str, Dict[str, Any]]]] = {}
        for key, entry in entries.items():
            libraries.setdefault((key.partition("|")[0], str(entry.get("library") or "")), []).append((key, entry))
        for (_name, library), records in libraries.items():
            self._each(records, handle, at_once=not dry_run and bool(library))
        for name, count in unconfigured.items():
            log_warning(LogTags.OVERLAYS, f"{count} badge record(s) of media server '{name}' {'would be ' if dry_run else ''}dropped: "
                                          "it is no longer configured, so there is nothing to put the clean poster back on")

    def _left_out(self, selected: Dict[str, List[Dict[str, Any]]]) -> Dict[str, Dict[str, Any]]:
        """Badge records in libraries overlays no longer cover (unticked, or their server gone)."""
        keys = {name: {str(lib.get("key", "")).rsplit("/", 1)[-1] for lib in libs} for name, libs in selected.items()}
        records = self._state["items"]
        return records.entries(k for k, (name, library, _kind) in list(records.known().items())
                               if library and library.rsplit("/", 1)[-1] not in keys.get(name, set()))

    def badge_on_server(self, items: List[Tuple[Any, Any]], *, dry_run: bool = False) -> Dict[str, int]:
        """A webhook's or a single upload's title, right after its uploads: each of `items` (an
        item and, for a season or an episode, its show) that has no Posterflow file gets the badge
        a run would give it, on the image the server has, when the option for its kind is on.
        Returns how many posters and cards went up and how many items failed. A dry run sends
        and saves nothing, and returns how many would go up."""
        counts = {"posters": 0, "cards": 0, "failed": 0}
        if not self.badges_server_images():
            return counts
        self.dry_run = self.dry_run or dry_run

        def reached() -> int:
            return self.stats["applied"] + self.stats["refreshed"] if dry_run else self.stats["server_sourced"]

        self._source_index = None  # the job's uploads are on record now
        for item, parent in items:
            episode = item.item_type == "episode"
            client = getattr(item, "client", None)
            name = str(getattr(client, "instance_name", "") or "")
            if client is None or not (self.server_cards if episode else self.server_sources):
                continue
            if not self._library_selected(name, item, parent) or self.source_for(client, item, parent) is not None:
                continue
            looked = (name, str(item.item_id))
            earlier = (self._snapshot(), dict(self.stats["by_state"])) if looked in self._looked_at else None
            sent, failed = reached(), self.stats["failed"]
            try:
                self._process(name, client, item, library=self._library_of(item) or (self._library_of(parent) if parent is not None else ""),
                              source=None, parent=parent, dry_run=dry_run)
            except Exception as exc:
                self.stats["failed"] += 1
                log_warning(LogTags.OVERLAYS, f"Overlay failed for {item.title}: {exc}")
            counts["cards" if episode else "posters"] += reached() - sent
            counts["failed"] += self.stats["failed"] - failed
            if earlier and not any(self.stats[count] != earlier[0][count] for count in self._WORK):
                # A later look of the same job (it waited for a server) found the item as the first left it: counted once
                self.stats.update(earlier[0], by_state=earlier[1])
            self._looked_at.add(looked)
        if not dry_run:
            self._commit_state()
        return counts

    def run(self, *, mode: str = "incremental", dry_run: bool = False,
            progress: Optional[ProgressCallback] = None, job_id: Optional[int] = None,
            rest_only: bool = False) -> Dict[str, Any]:
        """incremental: skip items whose badge, settings, poster file and server poster are
        unchanged (a settings edit is seen per item: each record carries the settings it was drawn
        with). full: recompose every badge, upload the ones whose pixels changed. rebuild:
        recompose and upload every badge, whatever is on the server, asking TMDB again for every
        title instead of trusting the cache.

        rest_only: the end of a full Asset Upload run, which has just badged every poster and
        card it had a file for. Only the items without one are looked at."""
        if not self.active:
            return self.restore_all(dry_run=dry_run, progress=progress, job_id=job_id)
        self.dry_run = self.dry_run or dry_run
        selected = self.selected_libraries()
        if not selected:
            log_warning(LogTags.OVERLAYS, "No media-server libraries selected for overlays — tick some on the Overlays page (or enable libraries under Settings → media servers)")
            return self.stats
        names = ", ".join(otype.label for otype, _ in self.active)
        source = "TMDB key set" if (not self._needs_tmdb or self.metadata.available) else "no TMDB key — status badges will be skipped"
        if rest_only:
            # This run's uploads are on record now: read them before the workers ask.
            self._source_index = None
            self._upload_index()
            log_info(LogTags.OVERLAYS, f"Badging the items with no Posterflow poster or card, on the image the server has: {names} ({source}){' (dry run)' if dry_run else ''}")
        else:
            log_info(LogTags.OVERLAYS, f"Overlays on: {names} ({source}); mode: {mode}{' (dry run)' if dry_run else ''}")
        self.metadata.begin_run(refresh=mode == "rebuild")
        self.lookups.begin_run(refresh=mode == "rebuild")
        self._state["items"].known()  # a run's look over the records dates from before it lists the servers
        if mode == "rebuild" and self._needs_tmdb and self.metadata.available:
            log_info(LogTags.OVERLAYS, "Rebuild: the TMDB cache is set aside, every title is asked again")

        instances = {inst["name"]: inst for inst in self.instances()}
        clients: Dict[str, Any] = {}
        work: List[Tuple[str, Any, str, List[Any], Dict[str, Any], bool]] = []
        seasons_wanted = self._apply_to_seasons()
        for name, libs in selected.items():
            instance = instances[name]
            client = self._client_factory(instance)
            if client is None:
                log_warning(LogTags.OVERLAYS, f"Cannot connect to {name} — skipping its libraries")
                continue
            client.instance_name = name
            clients[name] = client
            for lib in libs:
                lib_key = str(lib.get("key"))
                try:
                    items = [i for i in client.get_library_items(lib_key) if i.item_type in LIBRARY_TYPES]
                except Exception as exc:
                    log_warning(LogTags.OVERLAYS, f"{name} library '{lib.get('title')}': could not list items: {exc}")
                    continue
                shows = {i.item_id: i for i in items if i.item_type == "show"}
                seasons: Dict[str, Any] = {}
                # Seasons badged while "Season posters too" was on are still listed after it is
                # switched off, so they get their clean poster back instead of being forgotten.
                lib_keys = {lib_key} | {self._library_of(i, lib_key) for i in items[:1]}
                badged_seasons = set() if seasons_wanted else {
                    k for k, (server, library, kind) in self._state["items"].known().items()
                    if server == name and kind == "season" and library in lib_keys}
                if shows and (seasons_wanted or badged_seasons):
                    try:
                        for season in client.get_library_seasons(lib_key):
                            if season.parent_id in shows and (seasons_wanted or f"{name}|{season.item_id}" in badged_seasons):
                                seasons[season.item_id] = season
                    except Exception as exc:
                        log_warning(LogTags.OVERLAYS, f"{name} library '{lib.get('title')}': could not list seasons: {exc}")
                # Episodes are listed while a card overlay covers the library, or to give the ones
                # badged before their clean card back.
                cards_wanted = self.badges_cards(name, lib_key)
                badged_episodes = set() if cards_wanted else {
                    k for k, (server, library, kind) in self._state["items"].known().items()
                    if server == name and kind == "episode" and library in lib_keys}
                episodes: List[Any] = []
                episodes_listed = False
                if shows and (cards_wanted or badged_episodes):
                    try:
                        episodes = [e for e in client.get_library_episodes(lib_key)
                                    if e.show_id in shows and (cards_wanted or f"{name}|{e.item_id}" in badged_episodes)]
                        episodes_listed = True
                    except Exception as exc:
                        log_warning(LogTags.OVERLAYS, f"{name} library '{lib.get('title')}': could not list episodes: {exc}")
                log_info(LogTags.OVERLAYS, f"{name} · {lib.get('title')}: {len(items)} item(s)" + (f", {len(seasons)} season(s)" if seasons else "")
                         + (f", {len(episodes)} episode(s)" if episodes else ""))
                everything = items + list(seasons.values()) + episodes
                # A show's and a season's poster go by their episodes' files, and so does an episode's card.
                if self._reads_media(name, lib_key, CANVAS_POSTER) or (shows and self._reads_media(name, lib_key, CANVAS_CARD)):
                    self._load_library_media(name, client, lib_key, everything, f"{name} · {lib.get('title')}")
                work.append((name, client, lib_key, everything, shows, episodes_listed))

        total = sum(len(w[3]) for w in work)
        done = 0
        for name, client, lib_key, items, shows, episodes_listed in work:
            before = self._snapshot()

            ahead = {items[at].item_id: at for at in range(0, len(items), AHEAD)}

            def handle(item: Any) -> None:
                nonlocal done
                if job_id is not None:
                    check_cancelled(job_id)
                at = ahead.get(item.item_id)
                if at is not None:  # the first of the next AHEAD items: their records in one read
                    self._state["items"].read_ahead(f"{name}|{i.item_id}" for i in items[at:at + AHEAD])
                done += 1
                episode = item.item_type == "episode"
                parent = shows.get(item.show_id) if episode else shows.get(item.parent_id) if item.item_type == "season" else None
                source = self.source_for(client, item, parent)
                if rest_only and source is not None:
                    return  # the upload sent it, badged
                if progress:
                    progress("processing", done, total, f"Overlays: {item.parent_title} S{item.season_index or 0:02}E{item.index or 0:02}" if episode else f"Overlays: {item.title}")
                library = self._library_of(item, lib_key)
                try:
                    self._process(name, client, item, library=library, source=source,
                                  parent=parent, mode=mode, dry_run=dry_run)
                except Exception as exc:
                    self.stats["failed"] += 1
                    log_warning(LogTags.OVERLAYS, f"Overlay failed for {item.title}: {exc}")

            # Every item of a library is its own item on the server, so no two workers send to the same one
            self._each(items, handle, at_once=not dry_run)
            lib_title = next((str(l.get("title")) for l in selected.get(name, []) if str(l.get("key")) == lib_key), lib_key)
            log_info(LogTags.OVERLAYS, f"{name} · {lib_title}: {self._delta_text(before)}")
            # Collections are not walked, so their records are handled below.
            if not dry_run:
                self.forget_gone(name, lib_key, items, episodes=episodes_listed)
        # Collections never carry a badge: a record one has gets its clean poster back and goes.
        records = self._state["items"]
        badged_collections = records.entries(k for k, (_name, _library, kind) in list(records.known().items()) if kind == "collection")
        if badged_collections:
            log_info(LogTags.OVERLAYS, f"{len(badged_collections)} collection(s) carry a badge: putting the clean poster back")
            self._restore_entries(badged_collections, clients, dry_run=dry_run, progress=progress, job_id=job_id)
        left_out = self._left_out(selected)
        if left_out:
            log_info(LogTags.OVERLAYS, f"{len(left_out)} badged item(s) in libraries overlays no longer cover: putting the clean poster back")
            self._restore_entries(left_out, clients, dry_run=dry_run, progress=progress, job_id=job_id)
        if not dry_run:
            self._tidy_servers({k: v for k, v in clients.items() if v is not None})
        return self.stats


def build_server_engine(db: Session, client_factory: Optional[Callable[[Dict[str, Any]], Any]] = None) -> Optional[ServerOverlayEngine]:
    """The engine for a run or an upload job. With overlays off it still comes back while items
    carry a badge, so clean uploads can drop their records and a run can restore them; None
    only when there is nothing to do. An upload job hands in its own server clients, so the
    engine lists from what the job already read."""
    from .config import load_config, overlays_active

    config = load_config(db)
    if overlays_active(config):
        return ServerOverlayEngine(db, config, client_factory=client_factory)
    if not badged_count(db):
        return None
    return ServerOverlayEngine(db, {**config, "types": {k: {**v, "enabled": False} for k, v in config["types"].items()}}, client_factory=client_factory)
