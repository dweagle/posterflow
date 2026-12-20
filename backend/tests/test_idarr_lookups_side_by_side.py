"""A run checks several titles against TMDB at once: only the waits on TMDB overlap, a title's files
stay with one worker, and the run ends, and reads in the log, as a run one at a time does."""

import threading
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

import pytest
from loguru import logger

from core.config import settings as app_settings
from models.idarr import IdarrAssetCache
from services.idarr_runner import IdarrRunner, TmdbUnavailableError
from util.side_by_side import WORKERS, SideBySide

DAYS = 14
SHIPPED_WORKERS = IdarrRunner.LOOKUP_WORKERS  # read before the tests' own one-at-a-time default applies


def _file(test_db, tmp_path, name: str, tmdb_id: int, *, kind="movie", age: float | None = 20, season: int | None = None) -> dict:
    """One file of a title, its ids in the name. With an age, the title's cache row was last checked that many days ago."""
    imdb_id = f"tt{tmdb_id:07d}"
    runner = IdarrRunner(test_db)
    key = runner._asset_key(asset_type=kind, title=name, year=2020, tmdb_id=tmdb_id, imdb_id=imdb_id)
    if age is not None and not test_db.query(IdarrAssetCache).filter(IdarrAssetCache.asset_key == key).first():
        test_db.add(IdarrAssetCache(asset_key=key, title=name, year=2020, asset_type=kind, tmdb_id=tmdb_id, imdb_id=imdb_id, matched=True,
                                    payload_json="{}", last_checked_at=datetime.now(timezone.utc) - timedelta(days=age)))
        test_db.flush()
    path = tmp_path / f"{name} (2020) {{tmdb-{tmdb_id}}} {{imdb-{imdb_id}}}{f' - Season {season}' if season else ''}.jpg"
    path.write_bytes(b"x")
    return {"file_path": path, "title": name, "year": 2020, "type": kind, "tmdb_id": tmdb_id, "imdb_id": imdb_id, "has_id": True}


def _movies(test_db, tmp_path, count: int) -> list:
    assets = [_file(test_db, tmp_path, f"Title {n:02d}", n) for n in range(1, count + 1)]
    test_db.commit()
    return assets


def _tmdb(monkeypatch, *, verify=None, gone=(), wait=lambda tmdb_id: 0.0) -> list:
    """Stand in for TMDB; every ask is noted as (what, id). An id in `gone` no longer exists there."""
    asks = []

    def _verify(*, api_key, tmdb_id, asset_type, title, year=None, **_):
        asks.append(("verify", tmdb_id))
        if verify:
            verify(tmdb_id)
        time.sleep(wait(tmdb_id))
        if tmdb_id in gone:
            return None, None, "not_found"
        return {"id": tmdb_id, "title": title, "name": title, "release_date": f"{year}-01-01", "imdb_id": f"tt{tmdb_id:07d}"}, asset_type, None

    def _other_ids(*, api_key, tmdb_id, asset_type):
        asks.append(("other ids", tmdb_id))
        time.sleep(wait(tmdb_id))
        return {"imdb_id": f"tt{tmdb_id:07d}", "tvdb_id": 5000 + tmdb_id}

    def _search(*, api_key, title, asset_type, year, **_ids):
        asks.append(("search", title))
        time.sleep(wait(len(title)))
        return {"id": 9000 + len(title), "title": title, "name": title, "release_date": f"{year}-01-01"}, "exact"

    monkeypatch.setattr(IdarrRunner, "_tmdb_verify_id", staticmethod(_verify))
    monkeypatch.setattr(IdarrRunner, "_tmdb_external_ids", staticmethod(_other_ids))
    monkeypatch.setattr(IdarrRunner, "_tmdb_search", staticmethod(_search))
    return asks


def _run(test_db, assets, workers: int, monkeypatch, **more):
    monkeypatch.setattr(IdarrRunner, "LOOKUP_WORKERS", workers)
    return IdarrRunner(test_db)._enrich_assets_with_tmdb(assets, "key", frequency_days=DAYS, tvdb_frequency=DAYS, **more)


def test_a_run_uses_the_shared_worker_count():
    assert SHIPPED_WORKERS == WORKERS > 1


def test_the_waits_on_tmdb_overlap(test_db, tmp_path, monkeypatch):
    assets = _movies(test_db, tmp_path, 8)
    four_at_once = threading.Barrier(4)
    asks = _tmdb(monkeypatch, verify=lambda _id: four_at_once.wait(timeout=5))  # only four asks under way together get past it

    stats, _details = _run(test_db, assets, 4, monkeypatch)
    assert not four_at_once.broken and stats["errors"] == 0
    assert sorted(asks) == [("verify", n) for n in range(1, 9)]


def test_one_at_a_time_every_ask_is_made_by_the_run_itself(test_db, tmp_path, monkeypatch):
    assets = _movies(test_db, tmp_path, 5)
    threads = set()
    asks = _tmdb(monkeypatch, verify=lambda _id: threads.add(threading.current_thread().name))

    _run(test_db, assets, 1, monkeypatch)
    assert threads == {threading.current_thread().name}
    assert asks == [("verify", n) for n in range(1, 6)]


def _mixed_library(test_db, tmp_path) -> list:
    """Movies and shows due a recheck, a show's seasons, an id TMDB no longer has, a new title and one checked yesterday."""
    test_db.query(IdarrAssetCache).delete()
    assets = [_file(test_db, tmp_path, f"Movie {n:02d}", n) for n in range(1, 13)]
    for n in range(21, 27):
        assets += [_file(test_db, tmp_path, f"Show {n}", n, kind="show", season=season) for season in (None, 1, 2)]
    assets.append(_file(test_db, tmp_path, "Gone Movie", 13))
    assets.append(_file(test_db, tmp_path, "Fresh Movie", 40, age=1))
    assets.append(_file(test_db, tmp_path, "New Movie", 50, age=None))
    new = tmp_path / "Untagged Movie (2020).jpg"
    new.write_bytes(b"x")
    assets.append({"file_path": new, "title": "Untagged Movie", "year": 2020, "type": "movie"})
    test_db.commit()
    return assets


def test_a_side_by_side_run_ends_like_a_run_one_at_a_time(test_db, tmp_path, monkeypatch):
    ends = {}
    for workers in (1, 4):
        assets = _mixed_library(test_db, tmp_path)
        asks = _tmdb(monkeypatch, gone={13}, wait=lambda n: 0.08 if n in (1, 21) else 0.001 * (n % 4))  # two early titles are the last ones done
        began = datetime.now(timezone.utc).replace(tzinfo=None)
        stats, details = _run(test_db, assets, workers, monkeypatch)
        test_db.expire_all()
        rows = sorted((row.asset_key, row.asset_type, row.tmdb_id, row.tvdb_id, row.imdb_id, row.matched, row.payload_json,
                       row.last_checked_at.replace(tzinfo=None) >= began) for row in test_db.query(IdarrAssetCache))
        files = sorted((a["file_path"].name, a["type"], a.get("tmdb_id"), a.get("tvdb_id"), a.get("imdb_id"), a.get("has_id"),
                        a.get("match_reason"), a.get("new_title"), a.get("_cache_touch")) for a in assets)
        ends[workers] = (stats, details, files, rows, sorted(asks, key=str))

    assert ends[4] == ends[1]
    stats, details, _files, rows, asks = ends[4]
    assert stats["errors"] == 0 and ("search", "Gone Movie") in asks and ("search", "Untagged Movie") in asks
    assert sum(touched for *_row, touched in rows) >= 19  # the 12 movies, the 6 shows and the id that was gone


def test_a_titles_files_stay_with_one_worker_in_their_order(test_db, tmp_path, monkeypatch):
    assets = [_file(test_db, tmp_path, f"Show {n}", n, kind="show", season=season) for n in range(1, 9) for season in (None, 1, 2, 3)]
    test_db.commit()
    asks = _tmdb(monkeypatch, wait=lambda n: 0.002)
    handled: dict = {}
    row_of = IdarrRunner._cache_row_of

    def noted(self, asset, cache_map, cache_key):
        worker = threading.current_thread().name
        if worker.startswith("idarr-lookup"):
            handled.setdefault(asset["title"], []).append((worker, asset["file_path"].name))
        return row_of(self, asset, cache_map, cache_key)

    monkeypatch.setattr(IdarrRunner, "_cache_row_of", noted)
    _run(test_db, assets, 4, monkeypatch)

    assert len(handled) == 8 and len({worker for files in handled.values() for worker, _name in files}) > 1
    for files in handled.values():
        assert len({worker for worker, _name in files}) == 1
        assert ["Season" in name for _worker, name in files] == [False, True, True, True]  # the title's own poster first
        assert [name for _worker, name in files[1:]] == sorted(name for _worker, name in files[1:])
    assert sorted(asks) == sorted([("verify", n) for n in range(1, 9)] + [("other ids", n) for n in range(1, 9)])  # a title is asked about once, not per file


def test_two_titles_with_one_tmdb_id_ask_once_and_share_the_answer(test_db, tmp_path, monkeypatch):
    assets = [_file(test_db, tmp_path, "Alpha", 7), _file(test_db, tmp_path, "Alpha Two", 7)]
    test_db.commit()
    second_title_started = threading.Event()
    row_of = IdarrRunner._cache_row_of

    def noted(self, asset, cache_map, cache_key):
        if asset["title"] == "Alpha Two" and threading.current_thread().name.startswith("idarr-lookup"):
            second_title_started.set()
        return row_of(self, asset, cache_map, cache_key)

    def slow(_tmdb_id):
        assert second_title_started.wait(timeout=5)  # the second title reaches its own check while this ask is out
        time.sleep(0.05)

    monkeypatch.setattr(IdarrRunner, "_cache_row_of", noted)
    asks = _tmdb(monkeypatch, verify=slow)
    stats, _details = _run(test_db, assets, 4, monkeypatch)

    assert asks == [("verify", 7)] and stats["errors"] == 0
    assert all(asset["tmdb_id"] == 7 and asset["has_id"] for asset in assets)


def test_two_shows_with_one_tmdb_id_ask_for_its_other_ids_once(test_db, tmp_path, monkeypatch):
    assets = [_file(test_db, tmp_path, "Beta", 9, kind="show"), _file(test_db, tmp_path, "Beta Two", 9, kind="show")]
    test_db.commit()
    asks = _tmdb(monkeypatch, wait=lambda _n: 0.1)  # long enough for the second show to reach the same ask

    stats, _details = _run(test_db, assets, 4, monkeypatch)
    assert asks == [("verify", 9), ("other ids", 9)] and stats["errors"] == 0
    assert all(asset["tvdb_id"] == 5009 for asset in assets)


def test_the_log_reads_in_title_order(test_db, tmp_path, monkeypatch):
    assets = _movies(test_db, tmp_path, 3)
    monkeypatch.setattr(app_settings, "debug", True)
    lines: list[str] = []
    others_answered = threading.Semaphore(0)
    seen_while_the_first_ask_was_out: list[str] = []

    def answer(tmdb_id):
        if tmdb_id == 1:
            assert others_answered.acquire(timeout=5) and others_answered.acquire(timeout=5)
            time.sleep(0.05)
            seen_while_the_first_ask_was_out.extend(lines)
        else:
            others_answered.release()

    _tmdb(monkeypatch, verify=answer)
    sink = logger.add(lambda message: lines.append(message.record["message"]), level="INFO", format="{message}")
    try:
        _run(test_db, assets, 4, monkeypatch)
    finally:
        logger.remove(sink)

    told = [(word, n) for line in lines for word in ("Verifying", "Verified") for n in (1, 2, 3) if f"{word} existing TMDB ID {n}" in line]
    assert told == [("Verifying", 1), ("Verified", 1), ("Verifying", 2), ("Verified", 2), ("Verifying", 3), ("Verified", 3)]
    # the first title writes as it goes; the others, though answered first, wait for their place
    assert [line for line in seen_while_the_first_ask_was_out if "TMDB ID" in line] == [told_line for told_line in lines if "Verifying existing TMDB ID 1" in told_line]


def test_a_failed_ask_leaves_the_other_titles_checked(test_db, tmp_path, monkeypatch):
    assets = _movies(test_db, tmp_path, 6)

    def fail_one(tmdb_id):
        if tmdb_id == 3:
            raise RuntimeError("no answer")

    _tmdb(monkeypatch, verify=fail_one)
    stats, _details = _run(test_db, assets, 4, monkeypatch)

    assert stats["errors"] == 1
    assert [asset["_cache_touch"] for asset in sorted(assets, key=lambda a: a["tmdb_id"])] == [True, True, False, True, True, True]


def test_an_outage_stops_the_run_side_by_side_too(test_db, tmp_path, monkeypatch):
    assets = _movies(test_db, tmp_path, 40)

    def down(_tmdb_id):
        IdarrRunner._tmdb_note_failure("TMDB timed out")
        raise RuntimeError("timed out")

    asks = _tmdb(monkeypatch, verify=down)
    IdarrRunner._tmdb_note_success()
    try:
        with pytest.raises(TmdbUnavailableError):
            _run(test_db, assets, 4, monkeypatch)
    finally:
        IdarrRunner._tmdb_note_success()
    assert IdarrRunner.TMDB_ABORT_AFTER_CONSECUTIVE_FAILURES <= len(asks) < IdarrRunner.TMDB_ABORT_AFTER_CONSECUTIVE_FAILURES + 4


def test_the_progress_lines_sit_where_they_would_one_at_a_time(test_db, tmp_path, monkeypatch):
    logs = {}
    for workers in (1, 4):
        test_db.query(IdarrAssetCache).delete()
        assets = _movies(test_db, tmp_path, 30)
        monkeypatch.setattr(app_settings, "debug", True)
        _tmdb(monkeypatch, gone={7}, wait=lambda n: 0.15 if n == 1 else 0.0)  # the first title in the list is the last one done
        lines: list[str] = []
        sink = logger.add(lambda message: lines.append(message.record["message"]), level="INFO", format="{message}")
        try:
            _run(test_db, assets, workers, monkeypatch)
        finally:
            logger.remove(sink)
        logs[workers] = [line for line in lines if "TMDB ID" in line or "Processing " in line or "Searching" in line]

    assert logs[4] == logs[1]
    told = [line.split("• ")[-1].strip() for line in logs[4]]
    progress = [n for n, line in enumerate(told) if line.startswith("Processing ")]
    assert [told[n] for n in progress] == ["Processing 1/30 items... matched=1, unmatched=0, api_calls=0",
                                           "Processing 25/30 items... matched=25, unmatched=0, api_calls=1",
                                           "Processing 30/30 items... matched=30, unmatched=0, api_calls=1"]
    assert "TMDB ID 1:" in told[progress[0] - 1] and "TMDB ID 25:" in told[progress[1] - 1] and "TMDB ID 30:" in told[progress[2] - 1]
    assert progress[2] == len(told) - 1  # the last line, though the first title was the last one done


def test_progress_counts_the_assets_that_are_done(test_db, tmp_path, monkeypatch):
    assets = _movies(test_db, tmp_path, 30)
    _tmdb(monkeypatch, wait=lambda n: 0.15 if n == 1 else 0.0)  # the first title in the list is the last one done
    reported = []

    _run(test_db, assets, 4, monkeypatch, progress_callback=lambda done, total, _message: reported.append((done, total)))
    assert reported == [(1, 30), (25, 30), (30, 30)]


def _around() -> tuple:
    """Something a worker does its items inside. Returns it, the threads that went in, a count of those that came out, and a check: is the calling thread inside?"""
    went_in, came_out, mine = [], [], threading.local()

    @contextmanager
    def around():
        went_in.append(threading.current_thread().name)
        mine.inside = True
        try:
            yield
        finally:
            mine.inside = False
            came_out.append(threading.current_thread().name)

    return around, went_in, came_out, lambda: getattr(mine, "inside", False)


@pytest.mark.parametrize("workers", [1, 3])
def test_each_worker_does_all_its_items_inside_one_around(workers):
    side = SideBySide()
    around, went_in, came_out, inside = _around()
    handled = []

    def handle(item):
        handled.append((item, inside()))
        with side.off_turn():
            time.sleep(0.01)

    side.each(list(range(12)), handle, workers=workers, around=around)
    assert sorted(handled) == [(item, True) for item in range(12)]
    assert len(went_in) == workers and sorted(came_out) == sorted(went_in)
    if workers == 1:
        assert went_in == [threading.current_thread().name]


@pytest.mark.parametrize("workers", [1, 4])
def test_each_worker_keeps_one_connection_to_tmdb_open_for_all_its_lookups(test_db, tmp_path, monkeypatch, workers):
    assets = _movies(test_db, tmp_path, 12)
    kept, opened, closed, inside = _around()
    over_kept = []
    monkeypatch.setattr("services.tmdb.kept_connection", kept)
    _tmdb(monkeypatch, verify=lambda _id: over_kept.append(inside()), wait=lambda _id: 0.01)

    _run(test_db, assets, workers, monkeypatch)
    assert over_kept == [True] * 12
    assert len(opened) == workers and sorted(closed) == sorted(opened)

