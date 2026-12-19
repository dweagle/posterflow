"""A client's kept library listings (util/media_server/listings.py)."""

import pytest

import util.media_server.listings as listings
from util.media_server.listings import KEPT_READ_AGE, KeptListings
from util.media_server.types import MediaServerItem


def _reader(reads, library="1"):
    def read():
        reads.append(library)
        return [MediaServerItem(item_id=f"{library}-{n}", item_type="movie", title=f"Movie {n}", paths=[f"/m/{n}"]) for n in range(2)]
    return read


def test_a_library_is_read_once_and_then_listed_from_that_read():
    reads, kept = [], KeptListings(lambda: 0)
    first = kept.listed("1", _reader(reads))
    again = kept.listed("1", _reader(reads))
    assert reads == ["1"] and again == first
    assert all(a is not b for a, b in zip(first, again))  # items of the caller's own
    kept.listed("2", _reader(reads, "2"))
    kept.listed("1", _reader(reads), "Series")  # another kind of item of the same library is another read
    assert reads == ["1", "2", "1"]
    assert kept.kept("3") is None and [i.item_id for i in kept.kept("2")] == ["2-0", "2-1"]


def test_what_a_caller_does_to_its_items_never_reaches_the_next_listing():
    reads, kept = [], KeptListings(lambda: 0)
    first = kept.listed("1", _reader(reads))
    first[0].thumb_locked = True
    first[0].title = "Renamed"
    first.pop()
    second = kept.listed("1", _reader(reads))
    assert [(i.title, i.thumb_locked) for i in second] == [("Movie 0", None), ("Movie 1", None)]
    second[1].thumb_locked = False
    assert kept.listed("1", _reader(reads))[1].thumb_locked is None and reads == ["1"]


def test_a_library_the_client_changed_is_read_again_and_the_others_are_not():
    reads, kept = [], KeptListings(lambda: 0)
    kept.listed("1", _reader(reads))
    kept.listed("1", _reader(reads), "Series")
    kept.listed("2", _reader(reads, "2"))
    kept.changed("1")
    kept.listed("1", _reader(reads))
    kept.listed("1", _reader(reads), "Series")
    kept.listed("2", _reader(reads, "2"))
    assert reads == ["1", "1", "2", "1", "1"]
    kept.changed()  # a change the client cannot place: every library
    kept.listed("1", _reader(reads))
    kept.listed("2", _reader(reads, "2"))
    assert reads[5:] == ["1", "2"]


def test_a_read_past_its_age_is_read_again(monkeypatch):
    now = [5000.0]
    monkeypatch.setattr(listings.time, "monotonic", lambda: now[0])
    reads, kept = [], KeptListings(lambda: 0)
    kept.listed("1", _reader(reads))
    now[0] += KEPT_READ_AGE
    kept.listed("1", _reader(reads))
    assert reads == ["1"]
    now[0] += 1
    kept.listed("1", _reader(reads))
    assert reads == ["1", "1"]
    now[0] += KEPT_READ_AGE  # the age counts from the newer read
    kept.listed("1", _reader(reads))
    assert reads == ["1", "1"]


def test_a_read_the_client_gave_up_part_of_is_not_kept():
    gave_up, reads = [0], []
    kept = KeptListings(lambda: gave_up[0])

    def cut_short():
        gave_up[0] += 1
        return _reader(reads)()[:1]

    assert len(kept.listed("1", cut_short)) == 1
    assert len(kept.listed("1", _reader(reads))) == 2  # read again, whole this time
    kept.listed("1", _reader(reads))
    assert reads == ["1", "1"]


def test_a_read_that_fails_keeps_nothing():
    reads, kept = [], KeptListings(lambda: 0)

    def down():
        raise RuntimeError("down")

    with pytest.raises(RuntimeError):
        kept.listed("1", down)
    assert len(kept.listed("1", _reader(reads))) == 2 and reads == ["1"]


def test_a_read_that_a_change_landed_in_is_not_kept():
    """The change may have reached the server after its item was read: the read cannot be trusted to hold it."""
    reads, kept = [], KeptListings(lambda: 0)

    def read_while_changing():
        items = _reader(reads)()
        kept.changed("1")
        return items

    kept.listed("1", read_while_changing)
    kept.listed("1", _reader(reads))
    assert reads == ["1", "1"]
