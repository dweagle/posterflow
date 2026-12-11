"""Standalone poster tools (Tools page): prune superseded Plex uploads, reset posters to the
servers' own artwork. Both cover every enabled movie/show library; reset also forgets the
overlay badge records of the items it touches. Episode cards are a kind of their own: the
cleanup takes them with everything else, a reset only when a run asks for them."""

from __future__ import annotations

import json
import os
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from itertools import islice
from typing import Any, Callable, Dict, Iterator, List, Optional, Set, Tuple

from sqlalchemy.orm import Session

from core.job_cancel import JobCancelled, check_cancelled
from core.logging import LogTags, log_debug, log_info, log_warning
from models.setting import get_setting_value
from services.overlays.base import ItemContext
from services.overlays.config import load_config
from services.overlays.server import ServerOverlayEngine
from services.plex_bundles import UPLOAD_FOLDERS, _UPLOAD_NAME, is_plex_metadata_root, plex_item_bundle, plex_uploads_dir, prune_plex_uploads
from services.server_posters import stable_poster_key, upload_sha
from util.media_server.types import CAP_SQUAREART, IMAGE_KIND_BACKGROUND, IMAGE_KIND_CARD, IMAGE_KIND_LOGO, IMAGE_KIND_POSTER, IMAGE_KIND_SQUAREART, servers_without
from util.media_types import LIBRARY_TYPES

IMAGE_KINDS = (IMAGE_KIND_POSTER, IMAGE_KIND_BACKGROUND, IMAGE_KIND_LOGO, IMAGE_KIND_SQUAREART, IMAGE_KIND_CARD)  # every kind the tools handle, in UI order
# What a reset covers when it names no kinds: everything but the episode cards. A cleanup covers every kind.
RESET_DEFAULT_KINDS = tuple(k for k in IMAGE_KINDS if k != IMAGE_KIND_CARD)
NO_SQUAREART_SERVERS = servers_without(CAP_SQUAREART)
KIND_LABELS = {IMAGE_KIND_POSTER: "posters", IMAGE_KIND_BACKGROUND: "backgrounds", IMAGE_KIND_LOGO: "logos", IMAGE_KIND_SQUAREART: "square art",
               IMAGE_KIND_CARD: "episode cards"}
RESET_WORKERS = 4  # titles reset at the same time
RESET_BATCH = 24  # titles unlocked with one request, then handed to the workers together
WRITE_ACCESS_HINT = (f"Posterflow runs as uid {os.getuid()} (gid {os.getgid()}) and must be able to delete files in the Plex bundle folders: "
                      "run it with the Plex user's group (PGID), or add that group with EXTRA_GROUPS")


def _uploads_in(folder: Any, *, uploads_only: bool = False) -> int:
    """How many uploads an upload folder holds; none when it is not there. Plex keeps files of
    its own in an episode's folder: there only the files named like an upload count."""
    if folder is None:
        return 0
    try:
        with os.scandir(folder) as entries:
            return sum(1 for entry in entries if entry.is_file() and (not uploads_only or _UPLOAD_NAME.fullmatch(entry.name)))
    except OSError:
        return 0


def image_kinds(server_type: str) -> Tuple[str, ...]:
    """The kinds the tools handle on a server type, in UI order."""
    return tuple(k for k in IMAGE_KINDS if k != IMAGE_KIND_SQUAREART or server_type not in NO_SQUAREART_SERVERS)


def reset_default_kinds(server_type: str) -> Tuple[str, ...]:
    """What a reset on a server type covers when it names no kinds."""
    return tuple(k for k in image_kinds(server_type) if k != IMAGE_KIND_CARD)


def kind_applies(client: Any, item: Any, kind: str) -> bool:
    """An episode only carries its card and nothing else does; seasons only carry posters;
    Jellyfin and Tofa have no square art; for the rest the server says which of its items take
    the kind (a Tofa collection has no logo)."""
    item_type = getattr(item, "item_type", "")
    if item_type == "episode" or kind == IMAGE_KIND_CARD:
        return item_type == "episode" and kind == IMAGE_KIND_CARD
    if item_type == "season":
        return kind == IMAGE_KIND_POSTER
    if kind == IMAGE_KIND_SQUAREART and getattr(client, "server_type", "") in NO_SQUAREART_SERVERS:
        return False
    takes = getattr(client, "takes_image", None)
    return bool(takes(item, kind)) if callable(takes) else True


def server_kind(kind: str) -> str:
    """The image kind as the media server knows it: an episode's card is its poster image."""
    return IMAGE_KIND_POSTER if kind == IMAGE_KIND_CARD else kind
from util.media_server.client import create_media_server_client
from util.media_server.instances import instance_type, server_type_label

ProgressCallback = Callable[[str, int, int, str], None]


def instance_names(db: Session, server_type: str) -> List[str]:
    """Names of the configured media servers of one type (the same list the engine uses)."""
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
        if name and url and key and instance_type(inst) == server_type:
            out.append(name)
    return out


class PosterTools:
    """One instance per job. The overlay engine is only the keeper of badge records and of the
    Plex metadata paths here; the libraries covered are every enabled one."""

    def __init__(
        self,
        db: Session,
        *,
        instances: Optional[List[Dict[str, Any]]] = None,
        library_configs: Optional[List[Dict[str, Any]]] = None,
        client_factory: Optional[Callable[[Dict[str, Any]], Any]] = None,
    ) -> None:
        self.db = db
        self._client_factory = client_factory or (lambda inst: create_media_server_client(inst))
        self.engine = ServerOverlayEngine(db, load_config(db), instances=instances, library_configs=library_configs,
                                          client_factory=self._client_factory)
        self.stats: Dict[str, Any] = {"items": 0, "reset": 0, "already": 0, "failed": 0, "plex_pruned": 0, "plex_freed_bytes": 0,
                                      "instances": 0, "stopped": [], "skipped": [], "problems": {},  # per Plex server: stopped mid-run / skipped for its folder, and why
                                      "unwritable": 0,  # bundle folders the process may not delete in
                                      "shared": 0}  # items left alone: Plex could not say what another library's copy of the title shows
        self._warned: Set[Tuple[str, str]] = set()

    def instances_of(self, server_type: str) -> List[Dict[str, Any]]:
        return [inst for inst in self.engine.instances() if inst.get("type") == server_type]

    def enabled_libraries(self) -> Dict[str, List[Dict[str, Any]]]:
        """{instance name: [library dicts]} for every enabled movie/show library."""
        names = {inst["name"] for inst in self.engine.instances()}
        out: Dict[str, List[Dict[str, Any]]] = {}
        for cfg in self.engine.library_configs():
            name = str(cfg.get("instance_name") or "").strip()
            if name not in names:
                continue
            libs = [lib for lib in (cfg.get("libraries") or [])
                    if isinstance(lib, dict) and lib.get("enabled") and str(lib.get("type")) in LIBRARY_TYPES]
            if libs:
                out[name] = libs
        return out

    def _warn_once(self, key: Tuple[str, str], message: str) -> None:
        if key not in self._warned:
            self._warned.add(key)
            log_warning(LogTags.TOOLS, message)

    def _problem(self, name: str, outcome: str, message: str) -> None:
        """An instance the run gave up on ('stopped' mid-run or 'skipped' outright), and why."""
        self.stats[outcome].append(name)
        self.stats["problems"][name] = message
        log_warning(LogTags.TOOLS, message)

    @staticmethod
    def _label(item: Any, instance_name: str, parent: Any) -> str:
        return ServerOverlayEngine._label(ItemContext.from_server_item(item, instance_name, parent))

    def _walk(self, progress: Optional[ProgressCallback], job_id: Optional[int], what: str,
              *, server_type: Optional[str], include_collections: bool = False, include_episodes: bool = False,
              episodes_optional: bool = False,
              listed: Optional[List[Tuple[str, str, List[Any]]]] = None) -> Iterator[Tuple[Dict[str, Any], Any, Any, Any]]:
        """Yield (instance, client, item, parent) for every movie, show and season (and, when
        asked, collection and episode) on the servers of one type (every server when None). An
        episode's parent is its show. `listed` gets (instance name, library key, everything it
        lists) per library before the first item. With `episodes_optional` a library whose
        episodes cannot be listed is walked without them instead of being skipped."""
        instances = {inst["name"]: inst for inst in self.engine.instances()}
        work: List[Tuple[Dict[str, Any], Any, List[Any], Dict[str, Any]]] = []
        for name, libs in self.enabled_libraries().items():
            instance = instances[name]
            if server_type and instance.get("type") != server_type:
                continue
            client = self._client_factory(instance)
            if client is None:
                log_warning(LogTags.TOOLS, f"Cannot connect to {name} — skipping its libraries")
                continue
            client.instance_name = name
            for lib in libs:
                lib_key = str(lib.get("key"))
                try:
                    items = [i for i in client.get_library_items(lib_key) if i.item_type in LIBRARY_TYPES]
                    shows = {i.item_id: i for i in items if i.item_type == "show"}
                    seasons = [s for s in (client.get_library_seasons(lib_key) if shows else []) if s.parent_id in shows]
                    list_collections = getattr(client, "get_collections", None) if include_collections else None
                    collections = [c for c in (list_collections(lib_key) if callable(list_collections) else []) if c.item_type == "collection"]
                    episodes: List[Any] = []
                    if include_episodes and shows:
                        try:
                            episodes = [e for e in client.get_library_episodes(lib_key) if e.show_id in shows]
                        except Exception as exc:
                            if not episodes_optional:
                                raise
                            log_warning(LogTags.TOOLS, f"{name} library '{lib.get('title')}': could not list episodes, so its episode cards are left out: {exc}")
                except Exception as exc:
                    log_warning(LogTags.TOOLS, f"{name} library '{lib.get('title')}': could not list items: {exc}")
                    continue
                log_info(LogTags.TOOLS, f"{name} · {lib.get('title')}: {len(items)} item(s)" + (f", {len(seasons)} season(s)" if seasons else "")
                         + (f", {len(collections)} collection(s)" if collections else "") + (f", {len(episodes)} episode(s)" if episodes else ""))
                everything = items + seasons + collections + episodes
                work.append((instance, client, everything, shows))
                if listed is not None:
                    listed.append((name, lib_key, everything))
        total = sum(len(w[2]) for w in work)
        done = 0
        for instance, client, items, shows in work:
            for item in items:
                if job_id is not None:
                    check_cancelled(job_id)
                done += 1
                episode = item.item_type == "episode"
                if progress:
                    progress(what, done, total, f"{what}: {item.parent_title} S{item.season_index or 0:02}E{item.index or 0:02}" if episode else f"{what}: {item.title}")
                yield instance, client, item, shows.get(item.show_id) if episode else shows.get(item.parent_id) if item.item_type == "season" else None

    def plex_cleanup(self, *, kinds: Optional[List[str]] = None, dry_run: bool = False, progress: Optional[ProgressCallback] = None,
                     job_id: Optional[int] = None) -> Dict[str, Any]:
        """Prune superseded uploads of the chosen kinds (every kind when None) from every movie,
        show, season, episode and collection bundle, keeping the image Plex shows."""
        kinds = [k for k in (kinds or IMAGE_KINDS) if k in IMAGE_KINDS]
        paths = dict(self.engine.plex_metadata_paths)
        if not paths:
            log_warning(LogTags.TOOLS, "No Plex metadata path is set — nothing to clean (Tools page → Plex Metadata folders)")
            return self.stats
        self.stats["instances"] = len(paths)
        for name, root in list(paths.items()):
            if not is_plex_metadata_root(root):
                self._problem(name, "skipped", f"{name}: {root} is not a Plex Metadata folder (no Movies or TV Shows folder inside) — its libraries were skipped")
                paths.pop(name)
        log_info(LogTags.TOOLS, f"Cleaning superseded {', '.join(KIND_LABELS[k] for k in kinds)} uploads from Plex bundles{' (dry run)' if dry_run else ''}")
        verified: Set[str] = set()  # servers where an item's bundle folder was found: the path is theirs
        for instance, client, item, parent in self._walk(progress, job_id, "Cleaning", server_type="plex", include_collections=True,
                                                         include_episodes=IMAGE_KIND_CARD in kinds, episodes_optional=True):
            name = instance["name"]
            root = paths.get(name)
            if not root:
                if name not in self.stats["skipped"]:
                    self._warn_once((name, "path"), f"{name}: no Plex metadata path set — its libraries were skipped")
                continue
            if name in self.stats["stopped"]:
                continue
            self.stats["items"] += 1
            label = self._label(item, name, parent)
            folder = plex_uploads_dir(root, item, parent, IMAGE_KIND_POSTER)
            bundle = next((p for p in folder.parents if p.name.endswith(".bundle")), None) if folder is not None else None
            if bundle is not None and bundle.is_dir():
                verified.add(name)
            removed, freed, pruned_kinds = 0, 0, []
            for kind in kinds:
                if not kind_applies(client, item, kind):
                    continue
                # With fewer than two uploads nothing in the folder can be superseded, so Plex is not
                # asked what it shows. Until a bundle of this server has been seen, posters are asked
                # about anyway: an upload Plex shows with no folder for it is how a wrong path shows.
                card = kind == IMAGE_KIND_CARD
                if _uploads_in(plex_uploads_dir(root, item, parent, server_kind(kind)), uploads_only=card) < 2 and (kind != IMAGE_KIND_POSTER or name in verified):
                    continue
                if server_kind(kind) == IMAGE_KIND_POSTER:
                    selected = stable_poster_key(item)
                else:
                    lookup = getattr(client, "selected_image_key", None)
                    selected = lookup(item, kind) if callable(lookup) else ""
                result = prune_plex_uploads(root, item, parent, {upload_sha(selected)}, kind=server_kind(kind), dry_run=dry_run, client=client)
                if result.shared:  # what a copy in another library shows is unknown: the bundle is left alone
                    self.stats["shared"] += 1
                    log_debug(LogTags.TOOLS, f"{label} | Plex could not say if a copy in another library shares its bundle, or what that copy shows — left alone")
                    break
                if result.error:  # a folder it may not write to is skipped; the rest of the server is still tried
                    self.stats["unwritable"] += 1
                    self._warn_once((name, "write"), f"{name}: {result.error} — {WRITE_ACCESS_HINT}; folders like it are skipped and counted")
                    continue
                if result.missing and kind == IMAGE_KIND_POSTER:
                    miss = f"no upload bundle found for {label} under the Plex metadata path ({root}) — check the folder on the Tools page"
                    if name in verified:
                        self._warn_once((name, "bundle"), f"{name}: {miss}; nothing was pruned for it")
                    else:  # not one bundle of this server has been seen under the path: it is the wrong folder
                        self._problem(name, "stopped", f"Stopping the cleanup for {name}: {miss}; nothing was pruned on {name}")
                    break
                if result.removed:
                    removed += result.removed
                    freed += result.freed
                    pruned_kinds.append(UPLOAD_FOLDERS.get(kind, KIND_LABELS[kind]))
            if removed:
                self.stats["plex_pruned"] += removed
                self.stats["plex_freed_bytes"] += freed
                log_debug(LogTags.TOOLS, f"{label} | {'would prune' if dry_run else 'pruned'} {removed} superseded upload(s) ({freed / 1024 / 1024:.1f} MB; {', '.join(pruned_kinds)})")
        s = self.stats
        summary = (f"Plex cleanup{' (dry run)' if dry_run else ''}: {s['items']} item(s) checked, "
                   f"{'would remove' if dry_run else 'removed'} {s['plex_pruned']} superseded upload(s), {s['plex_freed_bytes'] / 1024 / 1024:.1f} MB")
        if s["stopped"]:
            summary += f"; stopped for {', '.join(s['stopped'])} (check the Metadata folder on the Tools page)"
        if s["skipped"]:
            summary += f"; {', '.join(s['skipped'])} skipped (not a Metadata folder)"
        if s["unwritable"]:
            summary += f"; {s['unwritable']} bundle folder(s) not writable by uid {os.getuid()}"
        if s["shared"]:
            summary += f"; {s['shared']} item(s) left alone: Plex could not say if a copy in another library shares their bundle, or what that copy shows"
        log_info(LogTags.TOOLS, summary)
        return self.stats

    def reset_posters(self, *, server_type: Optional[str] = None, kinds: Optional[List[str]] = None, dry_run: bool = False,
                      posterflow_only: bool = False, check_all: bool = False, progress: Optional[ProgressCallback] = None,
                      job_id: Optional[int] = None) -> Dict[str, Any]:
        """Put every item on the servers of one type (every server when None) back on the
        server's own images of the chosen kinds (every kind but the episode cards when None):
        badges and Posterflow uploads of those kinds are discarded. `posterflow_only` limits it
        to the images Posterflow uploaded or badged, leaving other apps' work alone. With a Plex
        Metadata folder set, an image whose upload folder holds no upload is already the server's
        own: Plex is not asked about it, unless `check_all` says to ask about every item (an item
        whose shown upload is gone from disk shows a blank image, and has no upload there). Titles go a batch at a time: one request unlocks the
        batch, then a few titles are reset at once, and each is reported when it is done. A run
        that is stopped finishes its batch and still forgets what it had reset by then."""
        kinds = [k for k in (kinds or RESET_DEFAULT_KINDS) if k in IMAGE_KINDS]
        cards = IMAGE_KIND_CARD in kinds
        which = f"{server_type_label(server_type)} servers" if server_type else "the media servers"
        log_info(LogTags.TOOLS, f"Resetting {', '.join(KIND_LABELS[k] for k in kinds)} on {which} to their own defaults"
                                + (", only the ones Posterflow uploaded or badged" if posterflow_only else "")
                                + (", asking the server about every item" if check_all else "") + (" (dry run)" if dry_run else ""))
        ours = self._posterflow_images() if posterflow_only else None
        forgotten: Dict[str, set] = {}  # kind → library keys where it was reset
        reports: deque = deque()  # each picked title's progress report, passed on once the title is done
        listed: List[Tuple[str, str, List[Any]]] = []
        walk = self._walk(lambda *report: reports.append(report), job_id, "Resetting", server_type=server_type, include_collections=True,
                          include_episodes=cards, listed=listed)
        try:
            with ThreadPoolExecutor(max_workers=RESET_WORKERS) as pool:
                while batch := list(islice(walk, RESET_BATCH)):
                    chosen = [(entry, [k for k in kinds if kind_applies(entry[1], entry[2], k) and (ours is None or ours(entry[0]["name"], entry[2], k))])
                              for entry in batch]
                    bare = [set() if check_all else self._nothing_uploaded(entry, applicable) for entry, applicable in chosen]
                    # Plex is asked only about the kinds that may show an upload.
                    plans = [(entry, [k for k in applicable if k not in none]) for (entry, applicable), none in zip(chosen, bare)]
                    self.stats["items"] += len(plans)
                    if dry_run:
                        self.stats["reset"] += sum(len(applicable) for _entry, applicable in plans)
                        self.stats["already"] += sum(len(none) for none in bare)
                        if progress:
                            progress(*reports[-1])
                        reports.clear()
                        continue
                    locked = self._unlock(plans)
                    outcomes = pool.map(lambda plan: self._reset_one(plan, locked), plans)
                    stopped: Optional[JobCancelled] = None
                    for (entry, applicable), none, (done, error, already) in zip(chosen, bare, outcomes):
                        self._after_reset(entry, applicable, {**done, **dict.fromkeys(none, True)}, error, forgotten, already | none, none)
                        report = reports.popleft()
                        if progress and stopped is None:
                            try:
                                progress(*report)
                            except JobCancelled as exc:  # the batch is under way on the server: account for all of it first
                                stopped = exc
                    if stopped is not None:
                        raise stopped
        finally:
            if not dry_run:
                if IMAGE_KIND_POSTER in kinds or cards:
                    # A badge record of an item the server no longer lists would never be reset.
                    # An empty listing says nothing about what is gone.
                    gone = sum(self.engine.forget_gone(name, lib_key, items, collections=True, episodes=cards) for name, lib_key, items in listed if items)
                    if gone:
                        log_info(LogTags.TOOLS, f"Forgot {gone} badge record(s) of items the server no longer lists (removed, or added again under a new id)")
                self.engine.flush()
                from services.asset_upload import AssetUploadService

                if forgotten or not cards:
                    uploader = AssetUploadService(self.db)
                    touched = sum(uploader.forget_uploads(keys, [kind]) for kind, keys in forgotten.items())
                    log_info(LogTags.TOOLS, f"Forgot {touched} upload record(s) for the reset libraries and kinds — the next Asset Upload run pushes those again, nothing else")
            s = self.stats
            log_info(LogTags.TOOLS, f"Reset: {s['reset']} image(s) back to the server default"
                                    + (f", {s['already']} already were" if s["already"] else "") + f", {s['failed']} failed"
                                    + (f"; removed {s['plex_pruned']} Plex upload(s), freed {s['plex_freed_bytes'] / 1024 / 1024:.1f} MB" if s["plex_pruned"] else ""))
        return self.stats

    def _nothing_uploaded(self, entry: Tuple[Dict[str, Any], Any, Any, Any], kinds: List[str]) -> Set[str]:
        """The kinds whose Plex upload folder holds no upload: whatever the item shows of them is
        the server's own (an upload, from any app and even one set by web address, is a file
        there). Only for an item whose bundle folder is found: a folder that is not there says
        nothing, so a wrong path or an unknown item still asks Plex."""
        instance, _client, item, parent = entry
        root = self.engine.plex_metadata_paths.get(instance["name"]) if instance.get("type") == "plex" else None
        if not root or not kinds:
            return set()
        bundle = plex_item_bundle(root, item, parent)
        if bundle is None or not bundle.is_dir():
            return set()
        bare: Set[str] = set()
        for kind in kinds:
            folder = plex_uploads_dir(root, item, parent, server_kind(kind))
            if folder is None:  # a season or an episode with no number: no folder to look in
                continue
            try:
                with os.scandir(folder) as entries:
                    if not any(entry.is_file() and _UPLOAD_NAME.fullmatch(entry.name) for entry in entries):
                        bare.add(kind)
            except FileNotFoundError:
                bare.add(kind)  # Plex makes the folder with the first upload
            except OSError:
                pass  # a folder that cannot be read says nothing either
        return bare

    def _posterflow_images(self) -> Callable[[str, Any, str], bool]:
        """Which images are Posterflow's: (instance name, item, kind) → did Posterflow upload an
        image of that kind to the item, or badge it? From the upload records and the badge records."""
        badged = set(self.engine._state["items"])  # "instance|item id": a badged poster, or a badged card on an episode
        uploaded: Dict[str, Dict[str, Optional[Set[str]]]] = {}  # kind → item id → the library keys it was sent to (None: any)
        from models.asset_upload import AssetUploadRecord
        from util.posters.scanner import artwork_type_of, card_numbers

        for record in self.db.query(AssetUploadRecord).all():
            name = os.path.basename(record.file_path)
            kind = IMAGE_KIND_CARD if card_numbers(name) else artwork_type_of(name) or IMAGE_KIND_POSTER
            try:
                ids = [str(i) for i in json.loads(record.uploaded_to_rating_keys or "[]")]
                libraries = {str(k) for k in json.loads(record.uploaded_to_library_keys or "[]")}
            except (json.JSONDecodeError, TypeError):
                continue
            known = uploaded.setdefault(kind, {})
            # A season file's record holds its show's id and 'season:<show id>:<season id>' per season it went to: the seasons are its items.
            seasons = [key.rsplit(":", 1)[-1] for key in ids if key.startswith("season:")]
            for item_id in seasons or ids:
                if item_id in known and known[item_id] is None:
                    continue
                known[item_id] = None if not libraries else (known.get(item_id) or set()) | libraries

        def ours(instance_name: str, item: Any, kind: str) -> bool:
            if server_kind(kind) == IMAGE_KIND_POSTER and f"{instance_name}|{item.item_id}" in badged:
                return True
            item_id = str(item.item_id)
            known = uploaded.get(kind, {})
            if item_id not in known:
                return False
            libraries = known[item_id]
            return libraries is None or str(item.library_key or "") in libraries  # an id another server also uses is not this item

        return ours

    @staticmethod
    def _unlock(plans: List[Tuple[Tuple[Dict[str, Any], Any, Any, Any], List[str]]]) -> Set[Tuple[int, str]]:
        """Unlock a batch's images: one request per server for the titles that share their kinds
        (seasons only carry posters). Returns (client, item id) of the titles that stayed locked."""
        groups: Dict[Tuple[int, Tuple[str, ...]], Tuple[Any, List[Any]]] = {}
        for (_instance, client, item, _parent), applicable in plans:
            if applicable:
                groups.setdefault((id(client), tuple(applicable)), (client, []))[1].append(item)
        locked: Set[Tuple[int, str]] = set()
        for (client_id, applicable), (client, items) in groups.items():
            try:
                failed = client.unlock_images(items, [server_kind(kind) for kind in applicable])
            except Exception as exc:
                log_debug(LogTags.TOOLS, f"Unlocking {len(items)} title(s) failed: {exc}")
                failed = {item.item_id for item in items}
            locked.update((client_id, item_id) for item_id in failed)
        return locked

    @staticmethod
    def _reset_one(plan: Tuple[Tuple[Dict[str, Any], Any, Any, Any], List[str]], locked: Set[Tuple[int, str]]) -> Tuple[Dict[str, bool], str, Set[str]]:
        """One title's reset, on a worker: ({kind: done}, why it failed, the kinds that already
        showed the server's own image). Only talks to the server."""
        (_instance, client, item, _parent), applicable = plan
        if not applicable:
            return {}, "", set()
        if (id(client), item.item_id) in locked:
            return {}, "its images could not be unlocked", set()
        already: Set[str] = set()
        try:
            done = client.reset_images(item, [server_kind(kind) for kind in applicable], unlocked=True, already=already)
            return {kind: bool(done.get(server_kind(kind))) for kind in applicable}, "", {kind for kind in applicable if server_kind(kind) in already}
        except Exception as exc:
            return {}, str(exc), set()

    def _after_reset(self, entry: Tuple[Dict[str, Any], Any, Any, Any], applicable: List[str], done: Dict[str, bool], error: str,
                     forgotten: Dict[str, set], already: Optional[Set[str]] = None, unasked: Optional[Set[str]] = None) -> None:
        """Count and log one title's reset, tidy its Plex bundle and drop its badge record. A kind
        that already showed the server's own image is counted apart; the rest is the same. A kind
        `unasked` had no upload in its folder: nothing to tidy there."""
        instance, client, item, parent = entry
        name = instance["name"]
        label = self._label(item, name, parent)
        root = self.engine.plex_metadata_paths.get(name) if instance.get("type") == "plex" else None
        if error:
            log_debug(LogTags.TOOLS, f"{label}: reset failed: {error}")
        for kind in applicable:
            if not done.get(kind):
                self.stats["failed"] += 1
                log_warning(LogTags.TOOLS, f"{name}: could not reset the {KIND_LABELS[kind]} of {label}")
                continue
            if already and kind in already:
                self.stats["already"] += 1
                log_debug(LogTags.TOOLS, f"{label} → already the server's own | {KIND_LABELS[kind]}")
            else:
                self.stats["reset"] += 1
                log_debug(LogTags.TOOLS, f"{label} → server default | {KIND_LABELS[kind]} reset")
            forgotten.setdefault(kind, set()).add(str(item.library_key or ""))
            if root and not (unasked and kind in unasked):  # a bundle another library's copy uses keeps what that copy shows
                result = prune_plex_uploads(root, item, parent, None, kind=server_kind(kind), client=client)
                self.stats["shared"] += int(result.shared)
                self.stats["plex_pruned"] += result.removed
                self.stats["plex_freed_bytes"] += result.freed
                if result.error:
                    self._warn_once((name, "prune"), f"{name}: {result.error} — {WRITE_ACCESS_HINT}; its old uploads stay in the Plex bundles")
            if server_kind(kind) == IMAGE_KIND_POSTER:
                self.engine.forget(name, item.item_id)

    def clean_jellyfin_image_cache(self) -> Dict[str, Any]:
        """Ask every Jellyfin server to run its own cache clean: replaced posters leave resized
        copies in the image cache, and the server's task removes the stale ones."""
        self.stats.update({"asked": 0, "failed": 0})
        for instance in self.instances_of("jellyfin"):
            name = instance["name"]
            client = self._client_factory(instance)
            try:
                ok = client is not None and client.run_scheduled_task("DeleteCacheFiles")
            except Exception as exc:
                ok = False
                log_debug(LogTags.TOOLS, f"{name}: cache clean request failed: {exc}")
            if ok:
                self.stats["asked"] += 1
                log_info(LogTags.TOOLS, f"{name}: asked Jellyfin to clean its image cache")
            else:
                self.stats["failed"] += 1
                log_warning(LogTags.TOOLS, f"{name}: could not start Jellyfin's cache clean (is the server reachable?)")
        return self.stats
