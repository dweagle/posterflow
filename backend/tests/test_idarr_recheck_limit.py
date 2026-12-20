"""Recheck Limit: with a number set, a run rechecks that many titles at most, the longest unchecked first,
and the rest wait for later runs. With none set, every title past its days is rechecked in the one run."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from models.idarr import IdarrAssetCache
from services.idarr_runner import IdarrRunner, rechecks_put_off

DAYS = 14


def _ago(days: float) -> datetime:
    return datetime.now(timezone.utc) - timedelta(days=days)


def _rows(*ages):
    """One row an age in days; None = never checked."""
    return [SimpleNamespace(id=n, last_checked_at=None if age is None else _ago(age)) for n, age in enumerate(ages, start=1)]


@pytest.mark.parametrize("limit", [None, 0, -3, "2"])
def test_without_a_limit_no_title_waits(limit):
    assert rechecks_put_off(_rows(40, 30, 20, 15, 2), DAYS, limit) == set()


def test_the_longest_unchecked_are_rechecked_and_the_rest_wait():
    rows = _rows(15, 20, 16, 19, 3, 1, None, 2)          # four of them due
    assert rechecks_put_off(rows, DAYS, 2) == {1, 3}      # the two checked 20 and 19 days ago go first


def test_a_run_with_no_more_due_than_the_limit_puts_nothing_off():
    assert rechecks_put_off(_rows(15, 16, 2, 2), DAYS, 2) == set()
    assert rechecks_put_off(_rows(2, 2, 2), DAYS, 1) == set()
    assert rechecks_put_off([], DAYS, 1) == set()


def test_the_limit_holds_however_long_a_title_has_waited():
    assert rechecks_put_off(_rows(400, 300, 200, 100), DAYS, 1) == {2, 3, 4}


def test_a_title_never_checked_is_not_put_off_and_takes_none_of_the_limit():
    assert rechecks_put_off(_rows(None, None, None, 20, 19), DAYS, 1) == {5}


def test_a_row_given_twice_counts_once_and_dates_with_and_without_a_zone_sort_together():
    rows = _rows(20, 19, 18)
    rows[1].last_checked_at = rows[1].last_checked_at.replace(tzinfo=None)
    assert rechecks_put_off(rows + rows, DAYS, 1) == {2, 3}


def _title(test_db, tmp_path, number: int, age: float, *, kind="movie"):
    name = f"Title {number:02d}"
    test_db.add(IdarrAssetCache(asset_key=f"{kind}::title{number:02d}::2020::tmdb={number}", title=name, year=2020, asset_type=kind,
                                tmdb_id=number, imdb_id=f"tt{number:07d}", matched=True, payload_json="{}", last_checked_at=_ago(age)))
    path = tmp_path / f"{name} (2020) {{tmdb-{number}}} {{imdb-tt{number:07d}}}.jpg"
    path.write_bytes(b"x")
    return {"file_path": path, "title": name, "year": 2020, "type": kind, "tmdb_id": number, "imdb_id": f"tt{number:07d}", "has_id": True}


def _asked(monkeypatch) -> list:
    """Every TMDB id a run verifies from here on."""
    asked = []

    def verify(*, api_key, tmdb_id, asset_type, title, year=None, **_):
        asked.append(tmdb_id)
        return {"id": tmdb_id, "title": title, "release_date": f"{year}-01-01", "imdb_id": f"tt{tmdb_id:07d}"}, asset_type, None

    monkeypatch.setattr(IdarrRunner, "_tmdb_verify_id", staticmethod(verify))
    monkeypatch.setattr(IdarrRunner, "_tmdb_external_ids", staticmethod(lambda **_kw: {}))
    return asked


def _checked(test_db) -> dict:
    test_db.expire_all()
    return {row.tmdb_id: row.last_checked_at for row in test_db.query(IdarrAssetCache)}


def _six_due_of_ten(test_db, tmp_path) -> list:
    """Ten titles, six of them due: the higher the number, the longer unchecked."""
    ages = {n: 15 + n for n in range(1, 7)} | {n: 2 for n in range(7, 11)}
    assets = [_title(test_db, tmp_path, n, age) for n, age in ages.items()]
    test_db.commit()
    return assets


def test_with_no_limit_a_run_rechecks_every_title_past_its_days(test_db, tmp_path, monkeypatch):
    assets = _six_due_of_ten(test_db, tmp_path)
    asked = _asked(monkeypatch)

    IdarrRunner(test_db)._enrich_assets_with_tmdb(assets, "key", frequency_days=DAYS, tvdb_frequency=DAYS)
    assert sorted(asked) == [1, 2, 3, 4, 5, 6]


def test_a_run_rechecks_up_to_the_limit_and_the_next_run_takes_the_next_ones(test_db, tmp_path, monkeypatch):
    assets = _six_due_of_ten(test_db, tmp_path)
    before = _checked(test_db)
    asked = _asked(monkeypatch)

    IdarrRunner(test_db)._enrich_assets_with_tmdb(assets, "key", frequency_days=DAYS, tvdb_frequency=DAYS, recheck_limit=2)
    assert sorted(asked) == [5, 6]
    after = _checked(test_db)
    assert all(after[n] == before[n] for n in (1, 2, 3, 4))  # a title that waits keeps its date, so it stays due
    assert all(after[n] > before[n] for n in (5, 6))
    assert all(asset["tmdb_id"] and asset["imdb_id"] for asset in assets)  # one that waits goes by its kept ids meanwhile

    asked.clear()
    again = [dict(asset) for asset in assets]
    IdarrRunner(test_db)._enrich_assets_with_tmdb(again, "key", frequency_days=DAYS, tvdb_frequency=DAYS, recheck_limit=2)
    assert sorted(asked) == [3, 4]


def test_a_new_title_is_looked_up_whatever_the_limit(test_db, tmp_path, monkeypatch):
    assets = [_title(test_db, tmp_path, n, 20) for n in (1, 2, 3)]
    test_db.commit()
    asked = _asked(monkeypatch)
    new = tmp_path / "Brand New (2021) {tmdb-99}.jpg"
    new.write_bytes(b"x")
    assets.append({"file_path": new, "title": "Brand New", "year": 2021, "type": "movie", "tmdb_id": 99, "has_id": True})

    IdarrRunner(test_db)._enrich_assets_with_tmdb(assets, "key", frequency_days=DAYS, tvdb_frequency=DAYS, recheck_limit=1)
    assert 99 in asked and len(asked) == 2  # the new one, and one of the three due


def test_a_show_that_waits_is_not_asked_for_its_other_ids_either(test_db, tmp_path, monkeypatch):
    assets = [_title(test_db, tmp_path, n, 15 + n, kind="show") for n in (1, 2, 3)]
    test_db.commit()
    asked = _asked(monkeypatch)
    others = []
    monkeypatch.setattr(IdarrRunner, "_tmdb_external_ids", staticmethod(lambda *, api_key, tmdb_id, asset_type: others.append(tmdb_id) or {}))

    IdarrRunner(test_db)._enrich_assets_with_tmdb(assets, "key", frequency_days=DAYS, tvdb_frequency=7, recheck_limit=1)
    assert asked == [3] and others == [3]


@pytest.mark.parametrize("saved, rechecked", [({}, [1, 2, 3, 4, 5, 6]), ({"recheck_limit": 2}, [5, 6]), ({"recheck_limit": 0}, [1, 2, 3, 4, 5, 6])])
def test_a_run_goes_by_the_number_in_its_settings(test_db, tmp_path, monkeypatch, saved, rechecked):
    _six_due_of_ten(test_db, tmp_path)
    asked = _asked(monkeypatch)

    IdarrRunner(test_db).run({"source_dir": str(tmp_path), "tmdb_api_key": "key", "dry_run": True, "frequency_days": DAYS, "tvdb_frequency": DAYS, **saved})
    assert sorted(asked) == rechecked


def test_the_setting_is_off_until_a_number_is_saved(client):
    assert client.get("/api/idarr/").json()["recheck_limit"] is None

    for sent, kept in ((250, 250), ("40", 40), (0, None), (-5, None), (None, None)):
        assert client.post("/api/idarr/", json={"recheck_limit": sent}).status_code == 200
        assert client.get("/api/idarr/").json()["recheck_limit"] == kept

    client.post("/api/idarr/", json={"recheck_limit": 250})
    assert client.post("/api/idarr/", json={"recheck_limit": "many"}).status_code == 422  # not a number: refused, the saved one stays
    assert client.get("/api/idarr/").json()["recheck_limit"] == 250
