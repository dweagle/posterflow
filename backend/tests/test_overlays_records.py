"""What a job keeps in memory of the overlay tables: the last few badge records it read and
where each one belongs, and the stored TMDB answers as text until one is asked for."""

import json
import threading
import time
from contextlib import contextmanager
from types import SimpleNamespace

from sqlalchemy.exc import OperationalError

from models.overlay import OverlayItem, OverlayMetadataCache
from services.overlays import records as records_mod
from services.overlays import server as server_mod
from services.overlays.base import ItemContext
from services.overlays.metadata import MetadataProvider
from services.overlays.records import BadgeRecords
from test_overlays import FakeClient, FakeMetadata, _Resp, _engine, _seed_items, _state_items
from test_overlays_side_by_side import Season, _side_by_side
from util.side_by_side import SideBySide


def _reads(records, monkeypatch):
    """The keys read from the table, in order."""
    asked = []
    read = records._read
    monkeypatch.setattr(records, "_read", lambda key: asked.append(key) or read(key))
    return asked


def _seed_placed(db, **placed):
    """Records with a library and a kind: _seed_placed(db, **{"1": ("2", "show")})."""
    for item_id, (library, kind) in placed.items():
        db.add(OverlayItem(instance="srv", item_id=item_id, library=library, item_type=kind, sig="s"))
    db.commit()


def test_a_record_is_read_when_it_is_asked_for_and_only_the_last_few_stay(test_db, monkeypatch):
    monkeypatch.setattr(records_mod, "RECENT", 3)
    _seed_items(test_db, 1, 2, 3, 4, 5)
    records = BadgeRecords(test_db)
    asked = _reads(records, monkeypatch)
    entry = records.get("srv|2")
    assert entry == {"instance": "srv", "sig": "s"} and records["srv|2"] is entry and "srv|2" in records
    assert "srv|9" not in records and records.get("srv|9") is None
    assert asked == ["srv|2", "srv|9"]  # the asks about one item cost one read, an item with no record too
    for item_id in (1, 3, 4, 5, 1, 3):
        assert records[f"srv|{item_id}"] == {"instance": "srv", "sig": "s"}
        assert len(records._recent) <= 3
    assert records._known is None and records._own == {}


def test_what_a_job_sets_or_drops_is_its_own_view(test_db):
    _seed_items(test_db, 1, 2, 3)
    records = BadgeRecords(test_db)
    drawn_again = {**records["srv|1"], "sig": "drawn again"}
    records["srv|1"] = drawn_again
    assert records.pop("srv|2", None) == {"instance": "srv", "sig": "s"} and records.pop("srv|8", None) is None
    records["srv|7"] = {"instance": "srv", "sig": "new"}
    assert records["srv|1"] is drawn_again and "srv|2" not in records and "srv|7" in records
    assert dict(records.items()) == {"srv|1": drawn_again, "srv|3": {"instance": "srv", "sig": "s"}, "srv|7": {"instance": "srv", "sig": "new"}}
    assert len(records) == 3 and sorted(records) == ["srv|1", "srv|3", "srv|7"]
    assert sorted(_state_items(test_db)) == ["srv|1", "srv|2", "srv|3"]  # the table is the engine's to write


def test_a_look_over_all_records_holds_where_they_belong_not_the_records(test_db, monkeypatch):
    _seed_placed(test_db, **{"1": ("2", "show"), "2": ("2", "episode"), "3": ("2", "episode"), "4": ("1", "movie")})
    records = BadgeRecords(test_db)
    records["srv|7"] = {"instance": "srv", "library": "2", "item_type": "episode", "sig": "new"}  # set and dropped before the look
    records.pop("srv|4")
    asked = _reads(records, monkeypatch)
    known = records.known()
    assert known == {"srv|1": ("srv", "2", "show"), "srv|2": ("srv", "2", "episode"), "srv|3": ("srv", "2", "episode"), "srv|7": ("srv", "2", "episode")}
    assert known["srv|2"] is known["srv|3"] is known["srv|7"]  # one tuple per library and kind
    assert asked == [] and records._recent == {}
    # It follows what the job sets and drops afterwards
    records["srv|8"] = {"instance": "srv", "library": "1", "item_type": "movie", "sig": "new"}
    records.pop("srv|1")
    assert records.known() is known and known["srv|8"] == ("srv", "1", "movie") and "srv|1" not in known
    # A record another job adds later is not in the look; asked for by key it is read
    _seed_placed(test_db, **{"6": ("2", "episode")})
    assert "srv|6" not in records.known() and len(records) == 4 and "srv|6" not in list(records)
    assert records["srv|6"]["item_type"] == "episode"


def test_records_read_ahead_cost_one_read_a_batch_and_stay_until_the_next(test_db, monkeypatch):
    monkeypatch.setattr(records_mod, "AHEAD", 2)
    _seed_items(test_db, 1, 2, 3)
    _seed_items(test_db, 1, instance="other")
    records = BadgeRecords(test_db)
    asked, statements = _reads(records, monkeypatch), []
    execute = test_db.execute
    monkeypatch.setattr(test_db, "execute", lambda *args, **kwargs: (statements.append(1), execute(*args, **kwargs))[1])
    records.read_ahead(["srv|1", "srv|2", "srv|9", "other|1", "other|7"])
    assert len(statements) == 3  # two batches of one server, one of the other
    assert records["srv|1"] == {"instance": "srv", "sig": "s"} and records["other|1"] == {"instance": "other", "sig": "s"}
    assert records.get("srv|9") is None and "other|7" not in records  # an item with no record is known too
    assert asked == [] and len(statements) == 3
    drawn_again = {"instance": "srv", "sig": "drawn again"}
    records["srv|2"] = drawn_again
    records.read_ahead(["srv|2", "srv|3"])
    assert records["srv|2"] is drawn_again and records["srv|3"]["sig"] == "s" and asked == []
    assert set(records._ahead) == {"srv|2", "srv|3"}  # the batch before is let go
    assert records["srv|1"]["sig"] == "s" and asked == ["srv|1"]


def test_a_record_read_ahead_never_outlives_the_jobs_own_change(test_db):
    _seed_items(test_db, 1, 2)
    engine = _engine(test_db, FakeClient(), FakeMetadata({}))
    held = engine._state["items"]
    held.read_ahead(["srv|1", "srv|2"])
    engine._set_entry("srv|1", {"instance": "srv", "sig": "drawn again"})
    engine._drop_entry("srv|2")
    engine._commit_state()
    assert held._own == {} and held["srv|1"]["sig"] == "drawn again" and held.get("srv|2") is None


def test_once_a_job_has_its_look_it_answers_whether_an_item_has_a_record(test_db, monkeypatch):
    _seed_items(test_db, 1, 2)
    records = BadgeRecords(test_db)
    asked = _reads(records, monkeypatch)
    assert "srv|1" in records and asked == ["srv|1"]  # a job about one title asks for its own
    records.known()
    assert "srv|2" in records and "srv|9" not in records and asked == ["srv|1"]
    records["srv|7"] = {"instance": "srv", "sig": "new"}
    records.pop("srv|1")
    assert "srv|7" in records and "srv|1" not in records
    _seed_items(test_db, 6)  # another job's, added since: not in the look, read when asked for
    assert "srv|6" not in records and records["srv|6"]["sig"] == "s"


def test_a_full_upload_run_reads_the_records_of_everything_but_episodes_up_front(test_db, monkeypatch):
    _seed_placed(test_db, **{"10": ("1", "movie"), "20": ("2", "show"), "21": ("2", "season"), "301": ("2", "episode"), "302": ("2", "episode")})
    engine = _engine(test_db, FakeClient(), FakeMetadata({}))
    held = engine._state["items"]
    engine.preload_records()
    asked = _reads(held, monkeypatch)
    assert set(held._ahead) == {"srv|10", "srv|20", "srv|21"}
    assert engine.tracks("srv", 10) and engine.tracks("srv", 301) and not engine.tracks("srv", 99)
    assert held["srv|20"]["item_type"] == "show" and asked == []
    assert held["srv|301"]["item_type"] == "episode" and asked == ["srv|301"]


def test_a_read_of_many_leaves_out_the_records_gone_by_now(test_db):
    _seed_items(test_db, 1, 2, 3)
    records = BadgeRecords(test_db)
    assert len(records) == 3
    test_db.query(OverlayItem).filter_by(item_id="2").delete()
    test_db.commit()
    assert sorted(records.entries(["srv|1", "srv|2", "srv|9"])) == ["srv|1"]
    assert sorted(key for key, _entry in records.items()) == ["srv|1", "srv|3"]


def test_a_table_that_cannot_be_read_warns_once(test_db, monkeypatch):
    _seed_items(test_db, 1)
    records = BadgeRecords(test_db)
    warned = []
    monkeypatch.setattr(records_mod, "log_warning", lambda _tag, text: warned.append(text))
    monkeypatch.setattr(test_db, "execute", lambda *a, **k: (_ for _ in ()).throw(OperationalError("select", {}, Exception("disk I/O error"))))
    assert "srv|1" not in records and "srv|2" not in records and records.known() == {}
    assert len(warned) == 1 and warned[0].startswith("Could not read the overlay state")


def test_an_engine_reads_no_badge_record_until_one_is_asked_for(test_db):
    _seed_items(test_db, 1, 2, 3)
    engine = _engine(test_db, FakeClient(), FakeMetadata({}))
    held = engine._state["items"]
    assert held._recent == {} and held._known is None
    assert engine.tracks("srv", 2) and not engine.tracks("srv", 9)
    engine.forget("srv", 2)
    engine.forget("srv", 9)
    assert held._own == {"srv|2": None} and not engine.tracks("srv", 2)
    engine.flush()
    assert held._own == {} and held._known is None and set(held._recent) == {"srv|9"}
    assert not engine.tracks("srv", 2) and sorted(_state_items(test_db)) == ["srv|1", "srv|3"]
    assert engine.badged_count() == 2


def test_a_record_the_engine_wrote_is_read_from_the_table_again(test_db):
    _seed_items(test_db, 1)
    engine = _engine(test_db, FakeClient(), FakeMetadata({}))
    held = engine._state["items"]
    drawn = {"instance": "srv", "sig": "drawn again", "library": "1", "item_type": "movie", "source_sha1": None}
    engine._set_entry("srv|1", drawn)
    assert held["srv|1"] is drawn and held._own == {"srv|1": drawn}
    engine._commit_state()
    stored = {"instance": "srv", "sig": "drawn again", "library": "1", "item_type": "movie"}
    assert held._own == {} and held["srv|1"] == stored == _state_items(test_db)["srv|1"]


def test_a_record_that_could_not_be_written_stays_the_jobs_own_view(test_db, monkeypatch):
    _seed_items(test_db, 1, 2)
    engine = _engine(test_db, FakeClient(), FakeMetadata({}))
    held = engine._state["items"]
    engine._set_entry("srv|1", {"instance": "srv", "sig": "drawn again"})
    engine._drop_entry("srv|2")
    with monkeypatch.context() as broken:
        broken.setattr(test_db, "commit", lambda: (_ for _ in ()).throw(OperationalError("commit", {}, Exception("database is locked"))))
        broken.setattr(test_db, "rollback", lambda: None)  # the test's own transaction holds the seeded rows
        engine._commit_state()
    assert held["srv|1"]["sig"] == "drawn again" and "srv|2" not in held and "srv|2" not in held.known()
    assert not engine._upserts and not engine._deletes  # not tried again


def test_a_record_another_job_adds_during_a_run_is_not_forgotten_as_gone(test_db):
    _seed_placed(test_db, **{"10": ("1", "movie"), "11": ("1", "movie")})
    engine = _engine(test_db, FakeClient(), FakeMetadata({}))
    engine._state["items"].known()  # the run's look, before it lists the server
    listed = [SimpleNamespace(item_id="10", library_key="1")]
    _seed_placed(test_db, **{"12": ("1", "movie")})  # added to the server and badged by another job since
    assert engine.forget_gone("srv", "1", listed) == 1
    engine.flush()
    assert sorted(_state_items(test_db)) == ["srv|10", "srv|12"]


def test_a_run_never_forgets_a_record_another_job_added_while_it_listed_the_server(test_db, monkeypatch):
    _seed_placed(test_db, **{"10": ("1", "movie"), "11": ("1", "movie")})
    client = FakeClient()
    engine = _engine(test_db, client, FakeMetadata({}))
    listing = client.get_library_items

    def get_library_items(key):
        if key == "1":
            _seed_placed(test_db, **{"12": ("1", "movie")})  # a movie added to the server and badged by another job meanwhile
        return listing(key)

    monkeypatch.setattr(client, "get_library_items", get_library_items)
    engine.run()
    engine.flush()
    assert sorted(_state_items(test_db)) == ["srv|12"]  # 10 has no badge to carry any more, 11 is gone from the server


def test_a_confirmed_server_image_is_saved_though_its_record_was_read_again_meanwhile(test_db, monkeypatch):
    monkeypatch.setattr(records_mod, "RECENT", 1)
    monkeypatch.setattr(records_mod, "AHEAD", 1)
    monkeypatch.setattr(server_mod, "AHEAD", 1)
    client = Season(6)
    first = _side_by_side(test_db, client)
    assert first.run()["applied"] == 6
    first.flush()
    together = threading.Barrier(2, timeout=10)  # two lookups under way at once: each one's record was read again by then
    lookup = client.selected_poster_key

    def selected_poster_key(item):
        together.wait()
        return lookup(item)

    monkeypatch.setattr(client, "selected_poster_key", selected_poster_key)
    engine = _side_by_side(test_db, client)
    assert engine.run()["current"] == 6
    engine.flush()
    assert sorted(e["server_key"] for e in _state_items(test_db).values()) == sorted(f"/thumb/{e.item_id}/1" for e in client.episodes["2"])


def test_a_run_reads_its_records_ahead_a_batch_at_a_time(test_db, monkeypatch):
    monkeypatch.setattr(records_mod, "AHEAD", 5)
    monkeypatch.setattr(server_mod, "AHEAD", 5)
    client = Season(12)
    first = _side_by_side(test_db, client)
    assert first.run()["applied"] == 12
    first.flush()
    engine = _side_by_side(test_db, client, 1)  # one at a time: side by side, an item still under way when the next batch is read asks again by itself
    held = engine._state["items"]
    asked, batches = _reads(held, monkeypatch), []
    read_ahead = held.read_ahead

    def counted(keys):
        keys = list(keys)
        batches.append(len(keys))
        read_ahead(keys)
        assert len(held._ahead) <= 5  # the batch before is let go

    monkeypatch.setattr(held, "read_ahead", counted)
    assert engine.run()["current"] == 12
    engine.flush()
    assert batches == [1, 5, 5, 4] and asked == []  # the movie library, then two shows and twelve episodes: none read by itself
    assert held._own == {} and len(held.known()) == 12 and all(type(where) is tuple for where in held.known().values())


def test_a_side_by_side_run_reads_the_table_one_worker_at_a_time(test_db, monkeypatch):
    client = Season(8)
    first = _side_by_side(test_db, client)
    assert first.run()["applied"] == 8
    first.flush()
    monkeypatch.setattr(records_mod, "AHEAD", 2)
    monkeypatch.setattr(server_mod, "AHEAD", 2)
    engine = _side_by_side(test_db, client, 4)
    held = engine._state["items"]
    reading, readers = [], set()

    def one_at_a_time(read):
        def watched(asked):
            assert not reading, "two workers read the table at the same moment"
            reading.append(1)
            readers.add(threading.current_thread().name)
            time.sleep(0.005)
            try:
                return read(asked)
            finally:
                reading.pop()
        return watched

    off_turn = SideBySide.off_turn

    @contextmanager
    def a_real_wait(side):
        with off_turn(side):
            time.sleep(0.005)  # as long as a server takes: another worker has the turn by then, on any Python
            yield

    monkeypatch.setattr(SideBySide, "off_turn", a_real_wait)
    monkeypatch.setattr(held, "_read", one_at_a_time(held._read))
    monkeypatch.setattr(held, "read_ahead", one_at_a_time(held.read_ahead))
    assert engine.run()["current"] == 8
    assert sum(name.startswith("overlay") for name in readers) >= 2


def test_stored_tmdb_answers_are_read_when_asked_for(test_db, monkeypatch):
    now = time.time()
    ended = {"data": {"status": "Ended", "first_air_date": "2010-01-01", "name": "Kept"}, "fetched_at": now - 3600}
    test_db.add(OverlayMetadataCache(key="tv:1", value=json.dumps(ended), fetched_at=ended["fetched_at"]))
    test_db.add(OverlayMetadataCache(key="tv:2", value="{not json", fetched_at=now - 3600))
    test_db.commit()
    asked = []

    def fake_get(url, params=None, timeout=None):
        asked.append(url.rsplit("/3", 1)[-1])
        return _Resp({"name": "Asked", "status": "Ended", "first_air_date": "2012-01-01"})

    def show(tmdb_id):
        return ItemContext(media_type="show", title="Show", year=2010, tmdb_id=tmdb_id, tvdb_id=None, imdb_id=None, season_number=None, rel_path=f"srv|{tmdb_id}")

    provider = MetadataProvider("key", now=now, db=test_db)
    monkeypatch.setattr(provider._session, "get", fake_get)
    assert provider._cache == {} and set(provider._kept) == {"tv:1", "tv:2"}
    first, again = provider.for_item(show(1)), provider.for_item(show(1))
    assert first["tmdb"] == ended["data"] and again["tmdb"] == first["tmdb"] and asked == []
    assert provider._cache == {} and provider.stats["cached"] == 2  # served from the text each time, nothing is kept as a record
    # An answer that cannot be read is asked for again; this run's own answer then serves, and is the one written.
    assert provider.for_item(show(2))["tmdb"]["name"] == "Asked" and provider.for_item(show(2))["tmdb"]["name"] == "Asked" and asked == ["/tv/2"]
    assert set(provider._cache) == {"tv:2"} and set(provider._kept) == {"tv:1"}
    provider.flush()
    later = MetadataProvider("key", now=now + 60, db=test_db)
    monkeypatch.setattr(later._session, "get", fake_get)
    assert later.for_item(show(2))["tmdb"]["name"] == "Asked" and later.for_item(show(1))["tmdb"]["name"] == "Kept" and asked == ["/tv/2"]
