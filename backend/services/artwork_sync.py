import re
from pathlib import Path
from typing import Any, Optional, Tuple

from services.sync_base import BaseSyncService
from models.artwork_drive import ArtworkDrive, ARTWORK_TYPES, ARTWORK_TYPE_SUBFOLDERS
from models.artwork import Artwork
from util.data.extract import extract_ids, extract_year
from util.fs_scan import iter_file_entries
from util.image_types import IMAGE_EXTENSIONS
from core.logging import LogTags, log_debug, log_warning

# Artwork image extensions (logos are PNG, backgrounds/squareart are JPG/WEBP).
ARTWORK_IMAGE_EXTENSIONS = IMAGE_EXTENSIONS

# Artwork drive layout: each subtype lives in its own subfolder.
ARTWORK_SUBFOLDER_SUBTYPES = [(t, ARTWORK_TYPE_SUBFOLDERS[t]) for t in ARTWORK_TYPES]

# Strip a trailing " - logo"/" - background"/" - squareart" suffix when parsing a title.
_SUBTYPE_SUFFIX_RE = re.compile(r"\s*-\s*(?:logo|background|squareart)s?\s*$", re.IGNORECASE)
# An episode card names its episode last: "Show (2020) {tvdb-1} - S01E01.jpg" (or "..._S01E01.jpg").
_CARD_SUFFIX_RE = re.compile(r"(?:\s*-\s*|_)S(\d+)E(\d+)\s*$", re.IGNORECASE)
_ID_TAG_RE = re.compile(r"\{[^}]*\}")
_YEAR_PAREN_RE = re.compile(r"\(\d{4}\)")


def _subtype_folders(folder: Path, types: list[str] | None) -> list[tuple[str, Path]]:
    if not folder.is_dir():
        return []
    return [
        (subtype, folder / subfolder_name)
        for subtype, subfolder_name in ARTWORK_SUBFOLDER_SUBTYPES
        if (types is None or subtype in types) and (folder / subfolder_name).is_dir()
    ]


def scan_artwork_files(folder: Path, types: list[str] | None = None) -> list[dict[str, Any]]:
    """Walk the logos/backgrounds/squareart subfolders and return one dict per image file.

    Subtype comes from which subfolder the file is in. Files outside those three
    subfolders are ignored. Shared by the sync indexer and the live drive scan.
    `types` limits the walk to a drive's subscribed artwork types (None = all).
    """
    results: list[dict[str, Any]] = []
    for subtype, sub in _subtype_folders(folder, types):
        for entry in iter_file_entries(sub, ARTWORK_IMAGE_EXTENSIONS):
            try:
                st = entry.stat()  # right after the listing, so NFS answers from its attribute cache
            except OSError:
                continue
            results.append({
                'name': entry.name,
                'path': entry.path,
                'size': st.st_size,
                'mtime': st.st_mtime,
                'artwork_type': subtype,
            })
    return results


def scan_artwork_keys(folder: Path, types: list[str] | None = None) -> set[str]:
    """File paths on disk for the pre-sync cleanup: listings only, no per-file stat.
    Raises OSError if any folder can't be read, so a flaky share never looks empty."""
    return {entry.path for _subtype, sub in _subtype_folders(folder, types) for entry in iter_file_entries(sub, ARTWORK_IMAGE_EXTENSIONS, strict=True)}


def card_episode(file_name: str) -> Optional[Tuple[int, int]]:
    """(season, episode) an episode card's drive name ends with, None when it names none."""
    m = _CARD_SUFFIX_RE.search(Path(file_name).stem)
    return (int(m.group(1)), int(m.group(2))) if m else None


def artwork_group_stem(file_name: str) -> str:
    """Filename stem minus the ' - logo' / ' - background' / ' - squareart' suffix, or a card's
    ' - S01E01'.

    The key that groups ONE item's artwork files across the type subfolders. Drives name them
    "Title (Year) {ids} - logo.png" / "... - background.jpg", so a plain splitext stem differs
    per type and groups nothing.
    """
    return _CARD_SUFFIX_RE.sub("", _SUBTYPE_SUFFIX_RE.sub("", Path(file_name).stem)).strip()


def parse_artwork_title(file_name: str) -> str:
    """Best-effort title: filename stem minus the subtype suffix, id tags and (year)."""
    stem = Path(file_name).stem
    stem = _CARD_SUFFIX_RE.sub("", _SUBTYPE_SUFFIX_RE.sub("", stem))
    stem = _ID_TAG_RE.sub("", stem)
    stem = _YEAR_PAREN_RE.sub("", stem)
    return re.sub(r"\s+", " ", stem).strip()


class ArtworkSyncService(BaseSyncService):
    """Syncs artwork drives (logos / backdrops / square art) into the `artwork` table via the
    shared sync engine — identical behavior to posters.

    Artwork drives lay files out in logos/backgrounds/squareart subfolders, so the match key is
    the full file path (a name can repeat across subtypes) and the one type-specific field is
    the artwork_type. Each row also carries the parsed title/year/ids (forward-looking, mirroring
    Poster.tmdb_id).
    """

    drive_model = ArtworkDrive
    content_model = Artwork
    content_drive_attr = "artwork_drive_id"
    key_attr = "file_path"
    log_tag = LogTags.SYNC
    log_tag_all = LogTags.SYNC_ALL
    asset_label = "artwork"
    third_field_label = "artwork_type"

    def _get_local_path(self, drive) -> Path:
        return drive.get_local_path(validate=False)

    def _scan_local_files(self, folder: Path, drive=None) -> list[dict[str, Any]]:
        return scan_artwork_files(folder, self._drive_types(drive))

    def _disk_keys(self, folder: Path, drive=None) -> set | None:
        try:
            return scan_artwork_keys(folder, self._drive_types(drive))
        except OSError as e:
            log_warning(LogTags.SYNC, f"Could not scan folder before sync, keeping its index as-is: {folder}: {e}", folder=str(folder))
            return None

    def _remote_exclude_dirs(self, drive) -> list[str]:
        """Skip the subfolders for artwork types this drive isn't subscribed to."""
        return list(drive.excluded_subfolders) if drive is not None else []

    @staticmethod
    def _drive_types(drive) -> list[str] | None:
        """Types this drive syncs — leftovers from a deselected type stay out of the index."""
        return list(drive.synced_type_list) if drive is not None else None

    def _file_key(self, file_info: dict) -> Any:
        return file_info['path']

    def _row_key(self, row) -> Any:
        return row.file_path

    def _query_existing_rows(self, drive_id: str):
        return (
            self.db.query(Artwork.id, Artwork.file_path, Artwork.file_name, Artwork.file_size, Artwork.file_mtime, Artwork.artwork_type)
            .filter(Artwork.artwork_drive_id == drive_id)
            .all()
        )

    def _new_content_row(self, drive_id: str, file_info: dict):
        return Artwork(artwork_drive_id=drive_id, file_path=file_info['path'], **self._metadata_fields(file_info))

    def _third_field_changed(self, existing, file_info: dict) -> bool:
        return existing.artwork_type != file_info['artwork_type']

    def _metadata_fields(self, file_info: dict) -> dict:
        name = file_info['name']
        tmdb_id, tvdb_id, imdb_id = extract_ids(name)
        return {
            'file_name': name,
            'artwork_type': file_info['artwork_type'],
            'title': parse_artwork_title(name),
            'year': extract_year(name),
            'tmdb_id': tmdb_id,
            'tvdb_id': tvdb_id,
            'imdb_id': imdb_id,
            'file_size': file_info['size'],
            'file_mtime': file_info['mtime'],
        }

    def _index_artwork(self, drive: ArtworkDrive) -> dict[str, Any]:
        """Standalone re-index (no rclone / no job) for the "refresh counts" endpoint: scan the
        drive folder and upsert Artwork rows. Returns total, per-type counts, add/update/delete.
        """
        folder = drive.get_local_path(validate=False)
        scanned = scan_artwork_files(folder, drive.synced_type_list)
        scanned_paths = {s['path'] for s in scanned}

        existing = (
            self.db.query(Artwork.id, Artwork.file_path, Artwork.file_size, Artwork.file_mtime, Artwork.artwork_type)
            .filter(Artwork.artwork_drive_id == drive.drive_id)
            .all()
        )
        existing_by_path = {r.file_path: r for r in existing}

        orphaned_ids = [r.id for path, r in existing_by_path.items() if path not in scanned_paths]
        deleted = 0
        if orphaned_ids:
            self.db.query(Artwork).filter(Artwork.id.in_(orphaned_ids)).delete(synchronize_session=False)
            deleted = len(orphaned_ids)

        added = 0
        updated = 0
        MTIME_TOLERANCE = 1.0
        pending_inserts: list[Artwork] = []
        pending_updates: list[dict[str, Any]] = []

        for s in scanned:
            ex = existing_by_path.get(s['path'])
            fields = self._metadata_fields(s)
            if ex:
                changed = (
                    ex.file_mtime is None
                    or abs((ex.file_mtime or 0.0) - s['mtime']) > MTIME_TOLERANCE
                    or ex.file_size != s['size']
                    or ex.artwork_type != s['artwork_type']
                )
                if changed:
                    pending_updates.append({'id': ex.id, 'last_processed': None, **fields})
                    updated += 1
            else:
                pending_inserts.append(Artwork(artwork_drive_id=drive.drive_id, file_path=s['path'], **fields))
                added += 1

        if pending_updates:
            self.db.bulk_update_mappings(Artwork, pending_updates)
        if pending_inserts:
            self.db.bulk_save_objects(pending_inserts)
        self.db.commit()

        by_type = {t: 0 for t in ARTWORK_TYPES}
        for s in scanned:
            by_type[s['artwork_type']] = by_type.get(s['artwork_type'], 0) + 1

        log_debug(
            LogTags.SYNC,
            f"Artwork re-index for '{drive.name}': {len(scanned)} files "
            f"({by_type['logo']} logos, {by_type['background']} backgrounds, {by_type['squareart']} squareart, {by_type['card']} episode cards | "
            f"{added} added, {updated} updated, {deleted} deleted)",
            drive=drive.name,
        )
        return {'total': len(scanned), 'by_type': by_type, 'added': added, 'updated': updated, 'deleted': deleted}
