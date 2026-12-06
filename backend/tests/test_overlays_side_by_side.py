"""An Overlays run handles several items at once: the waits on the server and the drawing
overlap, the engine's logic takes turns."""

import threading
import time

import pytest

from core.job_cancel import JobCancelled, clear_cancel, request_cancel
from models.overlay import OverlayItem
from test_overlays import FakeClient, FakeMetadata, _engine, _item, _sources, _state_items
from test_overlays_cards import OwnCardClient, _card, _card_bytes, _config, _episode


class Season(OwnCardClient):
    """A show with one season of episodes, each with a card of the server's own."""

    def __init__(self, count):
        super().__init__()
        self.episodes = {"2": [_episode(300 + n, 1, n) for n in range(1, count + 1)]}
        self.own = {e.item_id: {f"metadata://card/{e.item_id}": _card_bytes(color=(20 * n, 90, 120))} for n, e in enumerate(self.episodes["2"])}
        for episode in self.episodes["2"]:
            episode.client = self


def _cards():
    return _config({"episode_info": [_card("episode_info")]})


def _side_by_side(test_db, client, workers=2):
    engine = _engine(test_db, client, FakeMetadata({}), _cards())
    engine.RUN_WORKERS = workers
    return engine


def _threads_of(engine, monkeypatch):
    """The threads a run handles its items on."""
    seen = set()
    process = engine._process

    def watched(*args, **kwargs):
        seen.add(threading.current_thread().name)
        return process(*args, **kwargs)

    monkeypatch.setattr(engine, "_process", watched)
    return seen


def test_a_run_fetches_its_cards_side_by_side_and_records_each(test_db, monkeypatch):
    client = Season(8)
    together = threading.Barrier(2, timeout=10)  # passes only while two cards are being fetched at once
    fetch = client.server_poster

    def server_poster(item, ref="", frame=False):
        together.wait()
        return fetch(item, ref, frame)

    monkeypatch.setattr(client, "server_poster", server_poster)
    engine = _side_by_side(test_db, client)
    writing = []
    record = engine._set_entry

    def one_at_a_time(key, entry):
        assert not writing, "two items were recorded at the same moment"
        writing.append(1)
        time.sleep(0.01)
        try:
            return record(key, entry)
        finally:
            writing.pop()

    monkeypatch.setattr(engine, "_set_entry", one_at_a_time)
    steps = []
    stats = engine.run(progress=lambda phase, done, total, message: steps.append((done, total)))
    engine.flush()

    assert (stats["applied"], stats["failed"], stats["by_state"]) == (8, 0, {"EPISODE": 8})
    assert sorted(iid for iid, _raw in client.uploads) == [e.item_id for e in client.episodes["2"]]
    assert sorted(k for k, e in _state_items(test_db).items() if e["item_type"] == "episode") == [f"srv|{e.item_id}" for e in client.episodes["2"]]
    assert [done for done, _total in steps] == list(range(1, len(steps) + 1)) and {total for _done, total in steps} == {len(steps)}
    assert engine.off_turn().__class__.__name__ == "nullcontext"  # the run gave its turns back


def test_a_side_by_side_run_ends_like_a_run_one_at_a_time(test_db):
    def run(workers):
        client = Season(12)
        del client.own["305"]  # one episode has no card of the server's own
        engine = _side_by_side(test_db, client, workers)
        stats = dict(engine.run())
        engine.flush()
        state = _state_items(test_db)
        test_db.query(OverlayItem).delete()
        test_db.commit()
        return stats, state, sorted(client.uploads)

    alone, together = run(1), run(4)
    assert together == alone
    assert (alone[0]["applied"], alone[0]["no_poster"], len(alone[1])) == (11, 1, 11)


def test_the_run_after_an_upload_asks_the_server_side_by_side(test_db, monkeypatch):
    client = Season(6)
    first = _side_by_side(test_db, client)
    assert first.run()["applied"] == 6
    first.flush()
    assert {e["server_key"] for e in _state_items(test_db).values()} == {""}  # Plex is asked what it shows at the next run

    together = threading.Barrier(2, timeout=10)  # passes only while two lookups are under way at once
    lookup = client.selected_poster_key

    def selected_poster_key(item):
        together.wait()
        return lookup(item)

    monkeypatch.setattr(client, "selected_poster_key", selected_poster_key)
    client.uploads_before = len(client.uploads)
    engine = _side_by_side(test_db, client)
    stats = engine.run()
    engine.flush()
    assert (stats["current"], stats["refreshed"], len(client.uploads)) == (6, 0, client.uploads_before)
    assert sorted(e["server_key"] for e in _state_items(test_db).values()) == sorted(f"/thumb/{e.item_id}/1" for e in client.episodes["2"])


def test_a_lookup_never_writes_over_a_record_made_meanwhile(test_db, monkeypatch):
    client = Season(1)
    first = _side_by_side(test_db, client)
    first.run()
    first.flush()
    engine = _side_by_side(test_db, client)
    item = client.get_library_episodes("2")[0]
    key = f"srv|{item.item_id}"
    entry = engine._state["items"][key]
    newer = {**entry, "sig": "drawn again while Plex was being asked"}
    lookup = client.selected_poster_key

    def selected_poster_key(asked):
        engine._set_entry(key, newer)  # another worker's upload of the same item is recorded now
        return lookup(asked)

    monkeypatch.setattr(client, "selected_poster_key", selected_poster_key)
    assert engine._server_poster_changed(key, item, entry, "Live · S01E01", persist=True) == ""
    assert engine._state["items"][key] is newer


def test_a_failed_upload_counts_and_the_rest_go_on(test_db, monkeypatch):
    client = Season(8)
    upload = client.upload_image

    def upload_image(item, kind, filepath):
        if item.item_id == "303":
            raise ConnectionError("server went away")
        return upload(item, kind, filepath)

    monkeypatch.setattr(client, "upload_image", upload_image)
    engine = _side_by_side(test_db, client, 4)
    stats = engine.run()
    engine.flush()
    assert (stats["applied"], stats["failed"]) == (7, 1)
    assert "srv|303" not in _state_items(test_db) and len(_state_items(test_db)) == 7


def test_a_cancelled_run_starts_nothing_new_and_records_what_was_sent(test_db, monkeypatch):
    client = Season(16)
    upload = client.upload_image
    job_id = 987_001

    def upload_image(item, kind, filepath):
        if len(client.uploads) >= 3:
            request_cancel(job_id)
        time.sleep(0.02)
        return upload(item, kind, filepath)

    monkeypatch.setattr(client, "upload_image", upload_image)
    engine = _side_by_side(test_db, client)
    try:
        with pytest.raises(JobCancelled):
            engine.run(job_id=job_id)
    finally:
        clear_cancel(job_id)
    engine.flush()
    sent = sorted(f"srv|{iid}" for iid, _raw in client.uploads)
    assert 3 <= len(sent) < 16
    assert sorted(_state_items(test_db)) == sent  # every card sent is on record


def test_a_rehearsal_goes_one_at_a_time(test_db, monkeypatch):
    rehearsal = _side_by_side(test_db, Season(6), 4)
    seen = _threads_of(rehearsal, monkeypatch)
    assert rehearsal.run(dry_run=True)["applied"] == 6 and seen == {threading.current_thread().name}


def test_remove_all_gives_the_servers_own_cards_back_side_by_side(test_db, monkeypatch):
    client = Season(8)
    first = _side_by_side(test_db, client)
    assert first.run()["applied"] == 8
    first.flush()
    together = threading.Barrier(2, timeout=10)  # passes only while two cards are being given back at once
    restore = client.restore_server_poster

    def restore_server_poster(item, ref=""):
        together.wait()
        return restore(item, ref)

    monkeypatch.setattr(client, "restore_server_poster", restore_server_poster)
    off = _side_by_side(test_db, client)
    steps = []
    stats = off.restore_all(progress=lambda phase, done, total, message: steps.append((done, total)))
    off.flush()
    assert (stats["restored"], stats["failed"]) == (8, 0) and _state_items(test_db) == {}
    assert sorted(client.resets) == [(e.item_id, f"metadata://card/{e.item_id}") for e in client.episodes["2"]]
    assert steps == [(n, 8) for n in range(1, 9)]
    assert off.restore_all(dry_run=True)["restored"] == 8  # nothing left to restore: the count stays


def _two_libraries(test_db, tmp_path, *, library=True):
    """Six badged movies and six badged shows, each drawn on a poster file of Posterflow's."""
    client = FakeClient()
    client.items = {"1": [_item(100 + n, "movie", f"Film {n}", 2026) for n in range(6)],
                    "2": [_item(200 + n, "show", f"Show {n}", 2020, library="2") for n in range(6)]}
    engine = _side_by_side(test_db, client, 4)
    for lib, items in client.items.items():
        for item in items:
            source = _sources(tmp_path, item.item_id)[("srv", item.item_id)]
            engine._set_entry(f"srv|{item.item_id}", {"sig": "s", "source_path": source, "source_sha1": "a", "composite_sha1": "b", "title": item.title,
                                                    "instance": "srv", "library": lib if library else None, "item_type": item.item_type})
    under_way, peak = [], {"one library": 0, "libraries": 0}
    guard = threading.Lock()
    upload = client.upload_image

    def upload_image(item, kind, filepath):
        with guard:
            under_way.append(item.item_id[0])
            peak["one library"] = max(peak["one library"], len(under_way))
            peak["libraries"] = max(peak["libraries"], len(set(under_way)))
        time.sleep(0.02)
        with guard:
            under_way.remove(item.item_id[0])
        return upload(item, kind, filepath)

    client.upload_image = upload_image
    return client, engine, peak


def test_remove_all_takes_a_librarys_items_side_by_side_and_the_libraries_in_turn(test_db, tmp_path):
    """A title in two libraries has one bundle folder on Plex: its two copies are never given back at the same moment."""
    client, engine, peak = _two_libraries(test_db, tmp_path)
    stats = engine.restore_all()
    assert stats["restored"] == 12 and len(client.uploads) == 12 and engine._state["items"] == {}
    assert peak["one library"] >= 2 and peak["libraries"] == 1


def test_remove_all_takes_records_with_no_library_one_at_a_time(test_db, tmp_path):
    client, engine, peak = _two_libraries(test_db, tmp_path, library=False)
    assert engine.restore_all()["restored"] == 12 and peak["one library"] == 1
