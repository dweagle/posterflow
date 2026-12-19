"""An MDBList list is taken from the newest copy of it seen: an older copy handed out later is passed over."""

import json
import time

import pytest

from models.overlay import MDBLIST_COPY_KEY, OverlayMetadataCache
from services.overlays import lookups as lookups_mod
from services.overlays.lookups import LIST_COPY_SECONDS, Lookups, newest_mdblist
from services.overlays.metadata import MetadataProvider
from test_overlays_custom import _ctx

URL = "https://mdblist.com/lists/someone/top-10"
OLD, NEW = {"movie:tmdb:1", "movie:tmdb:949"}, {"movie:tmdb:1", "movie:tmdb:2"}  # Heat (949) is on the older copy only


@pytest.fixture(autouse=True)
def _own_shared():
    lookups_mod.clear_shared()
    yield
    lookups_mod.clear_shared()


@pytest.fixture
def answers(monkeypatch):
    """What MDBList hands out, one (keys, made) a read; the last one from then on."""
    queue = []
    monkeypatch.setattr(lookups_mod, "read_mdblist", lambda url: queue.pop(0) if len(queue) > 1 else queue[0])
    return queue


def _hours_ago(hours: float) -> float:
    return time.time() - hours * 3600


def test_an_older_copy_handed_out_later_is_passed_over(test_db, answers):
    older, newer = _hours_ago(18), _hours_ago(2)
    answers[:] = [(OLD, older), (NEW, newer), (OLD, older), (NEW, newer), (OLD, older)]
    assert [newest_mdblist(test_db, URL) for _ in answers[:]] == [OLD, NEW, NEW, NEW, NEW]


def test_a_newer_copy_replaces_the_kept_one(test_db, answers):
    answers[:] = [(NEW, _hours_ago(20)), (OLD, _hours_ago(1))]
    assert newest_mdblist(test_db, URL) == NEW and newest_mdblist(test_db, URL) == OLD
    kept = json.loads(test_db.get(OverlayMetadataCache, MDBLIST_COPY_KEY + URL).value)
    assert set(kept["keys"]) == OLD


def test_the_kept_copy_outlives_a_restart(test_db, answers):
    answers[:] = [(NEW, _hours_ago(2))]
    assert Lookups(test_db).listed(_ctx(tmdb_id=2, imdb_id=None), URL)
    lookups_mod.clear_shared()  # a restart: nothing is left in memory
    test_db.expire_all()
    answers[:] = [(OLD, _hours_ago(18))]
    again = Lookups(test_db)
    assert again.listed(_ctx(tmdb_id=2, imdb_id=None), URL) and not again.listed(_ctx(), URL)


def test_each_list_keeps_its_own_copy(test_db, answers):
    other = "https://mdblist.com/lists/someone/another"
    answers[:] = [(NEW, _hours_ago(2)), (OLD, _hours_ago(18))]
    assert newest_mdblist(test_db, URL) == NEW
    assert newest_mdblist(test_db, other) == OLD  # older than the first list's copy, and nothing to do with it


def test_a_kept_copy_stops_outranking_after_two_days(test_db, answers):
    answers[:] = [(NEW, time.time() - LIST_COPY_SECONDS - 60), (OLD, time.time() - LIST_COPY_SECONDS - 3600)]
    assert newest_mdblist(test_db, URL) == NEW
    assert newest_mdblist(test_db, URL) == OLD  # no copy that old is still handed out: the kept one's date is not to be trusted


def test_a_copy_of_unknown_age_is_taken_as_it_is_and_not_kept(test_db, answers):
    answers[:] = [(NEW, _hours_ago(2)), (OLD, None), (NEW, _hours_ago(2))]
    assert [newest_mdblist(test_db, URL) for _ in range(3)] == [NEW, OLD, NEW]
    assert set(json.loads(test_db.get(OverlayMetadataCache, MDBLIST_COPY_KEY + URL).value)["keys"]) == NEW


def test_a_kept_copy_that_cannot_be_read_counts_as_none(test_db, answers):
    test_db.add(OverlayMetadataCache(key=MDBLIST_COPY_KEY + URL, value="{not json", fetched_at=time.time()))
    test_db.commit()
    answers[:] = [(OLD, _hours_ago(18))]
    assert newest_mdblist(test_db, URL) == OLD
    assert set(json.loads(test_db.get(OverlayMetadataCache, MDBLIST_COPY_KEY + URL).value)["keys"]) == OLD


def test_without_a_database_the_read_is_taken_as_it_is(answers):
    answers[:] = [(NEW, _hours_ago(2)), (OLD, _hours_ago(18))]
    assert newest_mdblist(None, URL) == NEW and newest_mdblist(None, URL) == OLD


def test_the_same_copy_read_again_is_not_written_again(test_db, answers):
    answers[:] = [(NEW, _hours_ago(2))]
    newest_mdblist(test_db, URL)
    first = test_db.get(OverlayMetadataCache, MDBLIST_COPY_KEY + URL).fetched_at
    newest_mdblist(test_db, URL)
    test_db.expire_all()
    assert test_db.get(OverlayMetadataCache, MDBLIST_COPY_KEY + URL).fetched_at == first


def test_the_tmdb_records_are_loaded_without_the_list_copies(test_db, answers):
    answers[:] = [(NEW, _hours_ago(2))]
    newest_mdblist(test_db, URL)
    test_db.add(OverlayMetadataCache(key="tv:1", value=json.dumps({"data": {}, "fetched_at": time.time()}), fetched_at=time.time()))
    test_db.commit()
    assert set(MetadataProvider("key", db=test_db)._kept) == {"tv:1"}
