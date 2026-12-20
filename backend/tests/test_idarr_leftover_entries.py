"""IDarr's cleanup of cache entries no file goes by any more: it reads a poster folder at its top level,
and an artwork drive in its subfolders, where that drive keeps its files."""

import json
import os
from datetime import datetime, timedelta, timezone

import pytest

from models.idarr import IdarrAssetCache
from services.idarr_runner import IdarrRunner

NOW_NAME = "Looney Tunes (1929) {tvdb-72514} - background.jpg"
OLD_NAME = "Looney Tunes (1929) {tmdb-341615} {tvdb-72514} - background.jpg"


def _entries(test_db):
    """The entry of an id TMDB has dropped, which no file goes by any more, and the entry the file goes by now."""
    runner = IdarrRunner(test_db)
    left_over = runner._asset_key(asset_type="show", title="Looney Tunes", year=1929, tmdb_id=341615)
    in_use = runner._asset_key(asset_type="show", title="Looney Tunes", year=1929, tvdb_id=72514)
    names = {"canonical_title": "Looney Tunes", "canonical_year": 1929, "original_filenames": [OLD_NAME, NOW_NAME]}
    test_db.add(IdarrAssetCache(
        asset_key=left_over, title="Looney Tunes", year=1929, asset_type="show", matched=True, tmdb_id=341615, tvdb_id=72514,
        last_checked_at=datetime.now(timezone.utc) - timedelta(days=16), payload_json=json.dumps({**names, "current_filenames": []}),
    ))
    test_db.add(IdarrAssetCache(
        asset_key=in_use, title="Looney Tunes", year=1929, asset_type="show", matched=True, tvdb_id=72514,
        last_checked_at=datetime.now(timezone.utc), payload_json=json.dumps({**names, "current_filenames": [NOW_NAME]}),
    ))
    test_db.commit()
    return left_over, in_use


def _file(folder, name=NOW_NAME):
    folder.mkdir(exist_ok=True)
    (folder / name).write_bytes(b"x")


def _kept(test_db) -> set:
    test_db.expire_all()
    return {row.asset_key for row in test_db.query(IdarrAssetCache)}


def _clean(test_db, folder, in_use, *, in_subfolders) -> int:
    return IdarrRunner(test_db)._prune_inactive_cache_keys_for_source(folder, {in_use}, in_subfolders=in_subfolders)["removed_cache"]


def test_a_poster_folder_loses_the_entry_no_file_goes_by(test_db, tmp_path):
    _file(tmp_path)
    _left_over, in_use = _entries(test_db)

    assert _clean(test_db, tmp_path, in_use, in_subfolders=False) == 1
    assert _kept(test_db) == {in_use}


def test_an_artwork_drive_loses_it_too_though_its_files_sit_in_subfolders(test_db, tmp_path):
    _file(tmp_path / "backgrounds")
    _left_over, in_use = _entries(test_db)

    assert _clean(test_db, tmp_path, in_use, in_subfolders=True) == 1
    assert _kept(test_db) == {in_use}


def test_a_poster_folder_is_read_at_its_top_level_only(test_db, tmp_path):
    _file(tmp_path / "Archive")
    _file(tmp_path, "Another (2020) {tmdb-5}.jpg")
    left_over, in_use = _entries(test_db)

    assert _clean(test_db, tmp_path, in_use, in_subfolders=False) == 0
    assert _kept(test_db) == {left_over, in_use}


def test_an_entry_with_none_of_its_files_on_disk_is_not_this_cleanups_to_remove(test_db, tmp_path):
    _file(tmp_path / "backgrounds", "Another (2020) {tmdb-5} - background.jpg")
    left_over, in_use = _entries(test_db)

    assert _clean(test_db, tmp_path, in_use, in_subfolders=True) == 0
    assert _kept(test_db) == {left_over, in_use}


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read any folder")
def test_a_subfolder_that_cannot_be_read_does_not_stop_an_artwork_drives_cleanup(test_db, tmp_path):
    _file(tmp_path / "backgrounds")
    closed = tmp_path / "lost+found"
    closed.mkdir()
    closed.chmod(0)
    _left_over, in_use = _entries(test_db)

    try:
        assert _clean(test_db, tmp_path, in_use, in_subfolders=True) == 1
    finally:
        closed.chmod(0o755)


def test_an_artwork_drive_stops_asking_tmdb_on_every_run_for_an_id_tmdb_dropped(test_db, tmp_path, monkeypatch):
    _file(tmp_path / "backgrounds")
    _file(tmp_path / "logos", "Looney Tunes (1929) {tvdb-72514} - logo.png")
    left_over, _in_use = _entries(test_db)
    asked = []

    def tmdb_says(*, path, api_key, params=None, allow_404=False, **_):
        """The show's record is gone: its number is another kind's now, and a search finds nothing."""
        asked.append(path)
        if path == "/movie/341615":
            return {"id": 341615, "title": "Another Title Altogether", "release_date": "2007-01-01"}
        return {"results": [], "total_results": 0} if path.startswith("/search/") else None

    monkeypatch.setattr(IdarrRunner, "_tmdb_get_json", staticmethod(tmdb_says))
    settings = {"source_dir": str(tmp_path), "tmdb_api_key": "key", "dry_run": True, "frequency_days": 14, "tvdb_frequency": 14, "is_asset_drive": True}

    IdarrRunner(test_db).run(dict(settings))
    assert "/tv/341615" in asked  # the entry left over hands the files the dropped id one last time
    assert left_over not in _kept(test_db)

    asked.clear()
    IdarrRunner(test_db).run(dict(settings))
    assert asked == []
