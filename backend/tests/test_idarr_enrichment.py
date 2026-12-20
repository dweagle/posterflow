"""IDarr enrichment: TMDB search/retries, canonical titles, confidence flags,
external-id handling, and progress callbacks."""

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from models.idarr import IdarrAssetCache
from services.idarr_runner import IdarrRunner


def test_enrich_grouped_assets_reuses_single_tmdb_search(test_db, monkeypatch):
    runner = IdarrRunner(test_db)

    search_calls = 0
    external_calls = 0

    def fake_tmdb_search(*, api_key, title, asset_type, year, tmdb_id=None, tvdb_id=None, imdb_id=None):
        nonlocal search_calls
        search_calls += 1
        return {
            "id": 118357,
            "name": "1883",
            "first_air_date": "2021-12-19",
        }, "exact"

    def fake_tmdb_external_ids(*, api_key, tmdb_id, asset_type):
        nonlocal external_calls
        external_calls += 1
        return {
            "tvdb_id": 396390,
            "imdb_id": "tt13991232",
        }

    monkeypatch.setattr(IdarrRunner, "_tmdb_search", staticmethod(fake_tmdb_search))
    monkeypatch.setattr(IdarrRunner, "_tmdb_external_ids", staticmethod(fake_tmdb_external_ids))
    monkeypatch.setattr(
        IdarrRunner,
        "_tmdb_verify_id",
        staticmethod(
            lambda *, api_key, tmdb_id, asset_type, title, year=None, **_: (
                {"id": tmdb_id, "name": title, "first_air_date": "2021-12-19"},
                "show",
                None,
            )
        ),
    )

    assets = [
        {
            "file_path": Path("/tmp/1883 (2021) - Season 1.jpg"),
            "title": "1883",
            "year": 2021,
            "type": "show",
            "tmdb_id": None,
            "tvdb_id": None,
            "imdb_id": None,
            "has_id": False,
        },
        {
            "file_path": Path("/tmp/1883 (2021) - Specials.jpg"),
            "title": "1883",
            "year": 2021,
            "type": "show",
            "tmdb_id": None,
            "tvdb_id": None,
            "imdb_id": None,
            "has_id": False,
        },
    ]

    stats, _details = runner._enrich_assets_with_tmdb(
        assets,
        "fake-api-key",
        frequency_days=30,
        tvdb_frequency=7,
    )

    assert search_calls == 1
    assert external_calls == 1
    assert stats["tmdb_search_api_calls"] == 1
    assert stats["tmdb_external_id_api_calls"] == 1

    for asset in assets:
        assert asset["tmdb_id"] == 118357
        assert asset["tvdb_id"] == 396390
        assert asset["imdb_id"] == "tt13991232"
        assert asset["has_id"] is True


def test_enrich_asks_again_for_a_titles_next_file_when_tmdb_gave_neither_id(test_db, monkeypatch):
    runner = IdarrRunner(test_db)
    asked = []
    show = {"id": 118357, "name": "1883", "first_air_date": "2021-12-19"}
    monkeypatch.setattr(IdarrRunner, "_tmdb_search", staticmethod(lambda **kwargs: (show, "exact")))
    monkeypatch.setattr(IdarrRunner, "_tmdb_verify_id", staticmethod(lambda **kwargs: (show, "show", None)))
    monkeypatch.setattr(IdarrRunner, "_tmdb_external_ids", staticmethod(lambda *, api_key, tmdb_id, asset_type: asked.append(tmdb_id) or {"imdb_id": None, "tvdb_id": None}))
    assets = [
        {"file_path": Path(f"/tmp/1883 (2021) - {part}.jpg"), "title": "1883", "year": 2021, "type": "show", "tmdb_id": None, "tvdb_id": None, "imdb_id": None, "has_id": False}
        for part in ("Season 1", "Specials")
    ]

    runner._enrich_assets_with_tmdb(assets, "fake-api-key", frequency_days=30, tvdb_frequency=7)

    assert asked == [118357, 118357]


def test_idarr_runner_enrich_uses_cached_canonical_title_for_filename_generation_without_network_lookup(test_db, tmp_path, monkeypatch):
    runner = IdarrRunner(test_db)

    source_file = tmp_path / "Zack Snyder's Justice League Justice is Gray (2021).jpg"
    source_file.write_bytes(b"image")

    asset_key = runner._asset_key(
        asset_type="movie",
        title="Zack Snyder's Justice League Justice is Gray",
        year=2021,
    )

    cached_payload = {
        "status": "found",
        "canonical_title": "Zack Snyder's Justice League",
        "canonical_year": 2021,
        "current_filenames": [source_file.name],
        "original_filenames": [source_file.name],
    }
    test_db.add(
        IdarrAssetCache(
            asset_key=asset_key,
            title="Zack Snyder's Justice League Justice is Gray",
            year=2021,
            asset_type="movie",
            tmdb_id=791373,
            imdb_id="tt12361974",
            matched=True,
            payload_json=json.dumps(cached_payload),
            last_checked_at=datetime.now(timezone.utc),
        )
    )
    test_db.commit()

    def _fail_tmdb_search(*args, **kwargs):
        raise AssertionError("TMDB search should not run when cache is fresh")

    monkeypatch.setattr(IdarrRunner, "_tmdb_search", staticmethod(_fail_tmdb_search))

    assets = [
        {
            "file_path": source_file,
            "title": "Zack Snyder's Justice League Justice is Gray",
            "year": 2021,
            "type": "movie",
            "tmdb_id": None,
            "tvdb_id": None,
            "imdb_id": None,
            "has_id": False,
        }
    ]

    stats, _details = runner._enrich_assets_with_tmdb(
        assets,
        "fake-api-key",
        frequency_days=30,
        tvdb_frequency=7,
    )

    assert stats["tmdb_search_api_calls"] == 0
    assert assets[0]["tmdb_id"] == 791373
    assert assets[0]["imdb_id"] == "tt12361974"
    assert assets[0].get("new_title") == "Zack Snyder's Justice League"

    renamed = runner.generate_new_filename(assets[0], source_file.name)
    assert renamed.startswith("Zack Snyder's Justice League (2021)")
    assert "Justice is Gray" not in renamed


def test_idarr_runner_enrich_applies_cached_canonical_title_for_case_difference(test_db, tmp_path, monkeypatch):
    """Cached canonical title from TMDB wins over filename casing, including accent/case-only differences."""
    runner = IdarrRunner(test_db)

    source_file = tmp_path / "LEGO MARVEL Super Heroes Maximum Overload (2013).jpg"
    source_file.write_bytes(b"image")

    asset_key = runner._asset_key(
        asset_type="movie",
        title="LEGO MARVEL Super Heroes Maximum Overload",
        year=2013,
    )
    cached_payload = {
        "canonical_title": "LEGO Marvel Super Heroes Maximum Overload",
        "canonical_year": 2013,
        "current_filenames": [source_file.name],
        "original_filenames": [source_file.name],
    }
    test_db.add(
        IdarrAssetCache(
            asset_key=asset_key,
            title="LEGO MARVEL Super Heroes Maximum Overload",
            year=2013,
            asset_type="movie",
            tmdb_id=62576,
            imdb_id="tt3331092",
            matched=True,
            payload_json=json.dumps(cached_payload),
            last_checked_at=datetime.now(timezone.utc),
        )
    )
    test_db.commit()

    def _fail_tmdb_search(*args, **kwargs):
        raise AssertionError("TMDB search should not run when cache is fresh")

    monkeypatch.setattr(IdarrRunner, "_tmdb_search", staticmethod(_fail_tmdb_search))

    assets = [
        {
            "file_path": source_file,
            "title": "LEGO MARVEL Super Heroes Maximum Overload",
            "year": 2013,
            "type": "movie",
            "tmdb_id": 62576,
            "tvdb_id": None,
            "imdb_id": "tt3331092",
            "has_id": True,
        }
    ]

    _stats, _details = runner._enrich_assets_with_tmdb(
        assets,
        "fake-api-key",
        frequency_days=30,
        tvdb_frequency=7,
    )

    assert assets[0].get("new_title") == "LEGO Marvel Super Heroes Maximum Overload"
    renamed = runner.generate_new_filename(assets[0], source_file.name)
    assert renamed.startswith("LEGO Marvel Super Heroes Maximum Overload (2013)")


def test_idarr_runner_marks_low_confidence_alternate_as_review_required(test_db, tmp_path, monkeypatch):
    runner = IdarrRunner(test_db)

    source_file = tmp_path / "Zack Snyder's Justice League Justice is Gray (2021).jpg"
    source_file.write_bytes(b"image")

    def _fake_tmdb_search(*, api_key, title, asset_type, year, tmdb_id=None, tvdb_id=None, imdb_id=None):
        return {
            "id": 791373,
            "title": "Zack Snyder's Justice League",
            "release_date": "2021-03-18",
            "_idarr_match": {
                "confidence": "medium",
                "reason": "fuzzy_alternate",
                "score": 76,
                "candidate_title": "Zack Snyder's Justice League",
                "candidate_year": 2021,
            },
        }, "fuzzy_alternate"

    monkeypatch.setattr(IdarrRunner, "_tmdb_search", staticmethod(_fake_tmdb_search))
    monkeypatch.setattr(IdarrRunner, "_tmdb_external_ids", staticmethod(lambda **kwargs: {"imdb_id": "tt12361974", "tvdb_id": None}))

    assets = [
        {
            "file_path": source_file,
            "title": "Zack Snyder's Justice League Justice is Gray",
            "year": 2021,
            "type": "movie",
            "tmdb_id": None,
            "tvdb_id": None,
            "imdb_id": None,
            "has_id": False,
        }
    ]

    _stats, _details = runner._enrich_assets_with_tmdb(
        assets,
        "fake-api-key",
        frequency_days=30,
        tvdb_frequency=7,
    )

    assert assets[0]["tmdb_id"] == 791373
    assert assets[0]["imdb_id"] == "tt12361974"
    assert assets[0]["has_id"] is False
    assert assets[0].get("review_required") is True
    assert assets[0].get("pending_reason") == "low_confidence_alternate"
    assert assets[0].get("match_reason") == "low_confidence_alternate"


def test_idarr_runner_live_tmdb_title_always_wins_regardless_of_case(test_db, tmp_path, monkeypatch):
    """Live TMDB result is the canonical source — its title always wins even if the
    difference from the current asset title is casing only."""
    runner = IdarrRunner(test_db)

    source_file = tmp_path / "LEGO MARVEL Super Heroes Maximum Overload (2013).jpg"
    source_file.write_bytes(b"image")

    def _fake_tmdb_search(*, api_key, title, asset_type, year, tmdb_id=None, tvdb_id=None, imdb_id=None):
        return {
            "id": 249331,
            "title": "LEGO Marvel Super Heroes Maximum Overload",
            "release_date": "2013-01-01",
            "imdb_id": "tt3466264",
            "_idarr_match": {
                "confidence": "high",
                "reason": "exact",
                "score": 95,
                "candidate_title": "LEGO Marvel Super Heroes Maximum Overload",
                "candidate_year": 2013,
            },
        }, "exact"

    monkeypatch.setattr(IdarrRunner, "_tmdb_search", staticmethod(_fake_tmdb_search))
    monkeypatch.setattr(IdarrRunner, "_tmdb_external_ids", staticmethod(lambda **kwargs: {}))

    assets = [
        {
            "file_path": source_file,
            "title": "LEGO MARVEL Super Heroes Maximum Overload",
            "year": 2013,
            "type": "movie",
            "tmdb_id": None,
            "tvdb_id": None,
            "imdb_id": "tt3466264",
            "has_id": False,
        }
    ]

    _stats, _details = runner._enrich_assets_with_tmdb(
        assets,
        "fake-api-key",
        frequency_days=30,
        tvdb_frequency=7,
    )

    assert assets[0]["tmdb_id"] == 249331
    # TMDB is the canonical source; its title wins even for case-only differences.
    assert assets[0].get("new_title") == "LEGO Marvel Super Heroes Maximum Overload"


def test_idarr_runner_skips_external_ids_for_collections(test_db, tmp_path, monkeypatch):
    runner = IdarrRunner(test_db)

    source_file = tmp_path / "Troll Collection (2022) {tmdb-1180834}.jpg"
    source_file.write_bytes(b"image")

    external_calls = 0

    def _fake_tmdb_verify(*, api_key, tmdb_id, asset_type, title, year=None, **_):
        return {
            "id": 1180834,
            "name": "Troll Collection",
        }, "collection", None

    def _fake_tmdb_external_ids(*, api_key, tmdb_id, asset_type):
        nonlocal external_calls
        external_calls += 1
        return {"imdb_id": "tt9999999", "tvdb_id": 123456}

    monkeypatch.setattr(IdarrRunner, "_tmdb_verify_id", staticmethod(_fake_tmdb_verify))
    monkeypatch.setattr(IdarrRunner, "_tmdb_external_ids", staticmethod(_fake_tmdb_external_ids))

    assets = [
        {
            "file_path": source_file,
            "title": "Troll Collection",
            "year": 2022,
            "type": "collection",
            "tmdb_id": 1180834,
            "tvdb_id": None,
            "imdb_id": None,
            "has_id": True,
        }
    ]

    stats, _details = runner._enrich_assets_with_tmdb(
        assets,
        "fake-api-key",
        frequency_days=30,
        tvdb_frequency=7,
    )

    assert external_calls == 0
    assert stats["tmdb_external_id_api_calls"] == 0
    assert assets[0].get("imdb_id") is None
    assert assets[0].get("tvdb_id") is None


def test_idarr_runner_corrects_wrong_imdb_tag_against_fresh_cache(test_db, tmp_path, monkeypatch):
    """A show artwork file imported with a WRONG {imdb-...} tag self-heals: when the
    on-disk imdb disagrees with the authoritative (fresh) cache row, IDarr re-fetches
    external IDs by the known-good tmdb and OVERWRITES the wrong tag — even though the cache
    is fresh and a (wrong) imdb is already present. Verify/search must not run."""
    runner = IdarrRunner(test_db)

    key = runner._asset_key(asset_type="show", title="Doctor Who", year=1963, tmdb_id=121)
    test_db.add(IdarrAssetCache(
        asset_key=key,
        title="Doctor Who",
        year=1963,
        asset_type="show",
        tmdb_id=121,
        tvdb_id=76107,
        imdb_id="tt0056751",  # authoritative / correct
        matched=True,
        last_checked_at=datetime.now(timezone.utc),  # fresh → normally skips TMDB
    ))
    test_db.commit()

    external_calls = 0

    def _fake_external_ids(*, api_key, tmdb_id, asset_type):
        nonlocal external_calls
        external_calls += 1
        assert tmdb_id == 121  # fetched by the trusted tmdb, not a title/year re-search
        return {"imdb_id": "tt0056751", "tvdb_id": 76107}

    def _must_not_run(*args, **kwargs):
        raise AssertionError("verify/search must not run — correction goes through external_ids by tmdb")

    monkeypatch.setattr(IdarrRunner, "_tmdb_external_ids", staticmethod(_fake_external_ids))
    monkeypatch.setattr(IdarrRunner, "_tmdb_verify_id", staticmethod(_must_not_run))
    monkeypatch.setattr(IdarrRunner, "_tmdb_search", staticmethod(_must_not_run))

    art = tmp_path / "Doctor Who (1963) {tmdb-121} {tvdb-76107} {imdb-tt0167261} - background.jpg"
    art.write_bytes(b"img")

    assets = [{
        "file_path": art,
        "title": "Doctor Who",
        "year": 1963,
        "type": "show",
        "tmdb_id": 121,
        "tvdb_id": 76107,
        "imdb_id": "tt0167261",  # WRONG (LOTR) baked into the filename
        "has_id": True,
    }]

    runner._enrich_assets_with_tmdb(assets, "fake-api-key", frequency_days=30, tvdb_frequency=7)

    assert external_calls == 1
    assert assets[0]["imdb_id"] == "tt0056751"  # corrected from the authoritative source


def test_idarr_runner_reads_a_titles_other_ids_by_the_clients_rule(test_db, tmp_path, monkeypatch):
    """The file's IMDb tag disagrees with the cache, so TMDB is asked: an id in an odd shape is tidied, and an empty one leaves the file's own."""
    cases = [  # what TMDB gives as other ids -> the IMDb id the file ends up with
        ({"imdb_id": " tt0056751 ", "tvdb_id": "76107"}, "tt0056751"),
        ({"imdb_id": "", "tvdb_id": 0}, "tt0167261"),
    ]
    for number, (other_ids, imdb_id) in enumerate(cases, start=121):
        runner = IdarrRunner(test_db)
        key = runner._asset_key(asset_type="show", title="Doctor Who", year=1963, tmdb_id=number)
        test_db.add(IdarrAssetCache(asset_key=key, title="Doctor Who", year=1963, asset_type="show", tmdb_id=number, tvdb_id=76107,
                                    imdb_id="tt0056751", matched=True, last_checked_at=datetime.now(timezone.utc)))
        test_db.commit()
        monkeypatch.setattr(IdarrRunner, "_tmdb_external_ids", staticmethod(lambda *, api_key, tmdb_id, asset_type: other_ids))
        art = tmp_path / f"Doctor Who (1963) {{tmdb-{number}}} {{tvdb-76107}} {{imdb-tt0167261}} - background.jpg"
        art.write_bytes(b"img")
        assets = [{"file_path": art, "title": "Doctor Who", "year": 1963, "type": "show", "tmdb_id": number, "tvdb_id": 76107, "imdb_id": "tt0167261", "has_id": True}]

        runner._enrich_assets_with_tmdb(assets, "fake-api-key", frequency_days=30, tvdb_frequency=7)

        assert (assets[0]["imdb_id"], assets[0]["tvdb_id"]) == (imdb_id, 76107)


def test_idarr_runner_enrichment_emits_progress_callback_updates(test_db, tmp_path, monkeypatch):
    runner = IdarrRunner(test_db)

    def _fake_tmdb_verify(*, api_key, tmdb_id, asset_type, title, year=None, **_):
        payload = {
            "id": tmdb_id,
            "title": title,
            "name": title,
        }
        return payload, asset_type, None

    monkeypatch.setattr(IdarrRunner, "_tmdb_verify_id", staticmethod(_fake_tmdb_verify))
    # Uncached-but-tagged items now get a one-time authoritative re-verify; keep it offline.
    monkeypatch.setattr(
        IdarrRunner,
        "_tmdb_external_ids",
        staticmethod(lambda *, api_key, tmdb_id, asset_type: {}),
    )

    assets = []
    for index in range(30):
        source_file = tmp_path / f"Progress Movie {index} (2020).jpg"
        source_file.write_bytes(b"image")
        assets.append(
            {
                "file_path": source_file,
                "title": f"Progress Movie {index}",
                "year": 2020,
                "type": "movie",
                "tmdb_id": 500000 + index,
                "tvdb_id": None,
                "imdb_id": f"tt{7000000 + index}",
                "has_id": True,
            }
        )

    callback_updates: list[tuple[int, int, str]] = []

    runner._enrich_assets_with_tmdb(
        assets,
        "fake-api-key",
        frequency_days=30,
        tvdb_frequency=7,
        progress_callback=lambda current, total, message: callback_updates.append((current, total, message)),
    )

    assert callback_updates
    assert callback_updates[-1][0] == len(assets)
    assert callback_updates[-1][1] == len(assets)
    assert any("Checking" in message for _, _, message in callback_updates)


def test_idarr_runner_does_not_mark_low_confidence_when_existing_ids_present(test_db, tmp_path, monkeypatch):
    runner = IdarrRunner(test_db)

    source_file = tmp_path / "MASH (1972) - Season 1.jpg"
    source_file.write_bytes(b"image")

    def _fake_tmdb_search(*, api_key, title, asset_type, year=None, tmdb_id=None, tvdb_id=None, imdb_id=None):
        return {
            "id": 918,
            "name": "M*A*S*H",
            "first_air_date": "1972-09-17",
        }, "alternate_title"

    def _fake_classify_search_match(*, candidate, title, year):
        return {
            "confidence": "low",
            "reason": "alternate_title",
            "score": 40,
        }

    monkeypatch.setattr(IdarrRunner, "_tmdb_search", staticmethod(_fake_tmdb_search))
    monkeypatch.setattr(IdarrRunner, "_tmdb_external_ids", staticmethod(lambda **_about: {}))
    monkeypatch.setattr(IdarrRunner, "_classify_search_match", staticmethod(_fake_classify_search_match))

    assets = [
        {
            "file_path": source_file,
            "title": "MASH",
            "year": 1972,
            "type": "show",
            "tmdb_id": None,
            "tvdb_id": 70994,
            "imdb_id": "tt0068098",
            "has_id": True,
        }
    ]

    _stats, _details = runner._enrich_assets_with_tmdb(
        assets,
        "fake-api-key",
        frequency_days=30,
        tvdb_frequency=7,
    )

    assert assets[0].get("review_required") is not True
    assert assets[0].get("pending_reason") != "low_confidence_alternate"
    assert assets[0].get("has_id") is True


def test_idarr_runner_rename_files_skips_review_required_low_confidence_alternate(test_db, tmp_path):
    runner = IdarrRunner(test_db)

    source_file = tmp_path / "Zack Snyder's Justice League Justice is Gray (2021).jpg"
    source_file.write_bytes(b"image")

    rename_results = runner.rename_files(
        assets=[
            {
                "file_path": source_file,
                "title": "Zack Snyder's Justice League Justice is Gray",
                "year": 2021,
                "type": "movie",
                "tmdb_id": 791373,
                "imdb_id": "tt12361974",
                "new_title": "Zack Snyder's Justice League",
                "new_year": 2021,
                "review_required": True,
            }
        ],
        dry_run=False,
    )

    assert rename_results["renamed_count"] == 0
    assert rename_results["skipped_count"] == 1
    assert rename_results["duplicate_conflicts"] == 0
    assert source_file.exists() is True
    assert any(
        str(row.get("reason") or "") == "review_required_low_confidence_alternate"
        for row in rename_results.get("operation_rows") or []
    )


def test_idarr_runner_tmdb_search_flags_ambiguous_when_multiple_exact_title_year_matches_exist(test_db, monkeypatch):
    runner = IdarrRunner(test_db)

    class _MockResponse:
        def raise_for_status(self):
            return None

        def json(self):
            return {
                "results": [
                    {"id": 101, "title": "The Office", "first_air_date": "2005-01-01"},
                    {"id": 102, "title": "The Office", "first_air_date": "2005-01-01"},
                ]
            }

    monkeypatch.setattr("services.idarr_runner.requests.get", lambda *args, **kwargs: _MockResponse())

    def _ranked(*, title, year, candidates, query_title):
        return [
            {
                "candidate": {"id": 101, "title": "The Office", "first_air_date": "2005-01-01"},
                "score": 82,
                "reason": "exact_title_year",
                "confidence": "high",
                "candidate_title": "The Office",
                "candidate_year": 2005,
                "ratio": 1.0,
            },
            {
                    "candidate": {"id": 102, "title": "The Office", "first_air_date": "2005-01-01"},
                "score": 80,
                "reason": "fuzzy_title_year",
                "confidence": "medium",
                    "candidate_title": "The Office",
                "candidate_year": 2005,
                "ratio": 0.94,
            },
        ]

    monkeypatch.setattr(IdarrRunner, "_rank_tmdb_candidates", staticmethod(_ranked))

    candidate, reason = runner._tmdb_search(
        api_key="fake-key",
        title="The Office",
        asset_type="show",
        year=2005,
    )

    assert candidate is None
    assert reason == "ambiguous"


def test_idarr_runner_tmdb_search_retries_with_transformed_title(test_db, monkeypatch):
    runner = IdarrRunner(test_db)
    seen_queries: list[str] = []

    class _MockResponse:
        def __init__(self, query: str):
            self.query = query

        def raise_for_status(self):
            return None

        def json(self):
            if self.query == "Spider_Man":
                return {"results": []}
            if self.query == "Spider Man":
                return {
                    "results": [
                        {"id": 321, "title": "Spider Man", "release_date": "2002-05-01"}
                    ]
                }
            return {"results": []}

    def _mock_get(url, params=None, timeout=20):
        query = str((params or {}).get("query") or "")
        seen_queries.append(query)
        return _MockResponse(query)

    monkeypatch.setattr("services.idarr_runner.requests.get", _mock_get)

    candidate, reason = runner._tmdb_search(
        api_key="fake-key",
        title="Spider_Man",
        asset_type="movie",
        year=2002,
    )

    assert candidate is not None
    assert candidate.get("id") == 321
    assert reason in {"exact", "fuzzy_title_year", "fuzzy_title"}
    assert "Spider_Man" in seen_queries
    assert "Spider Man" in seen_queries


def test_idarr_runner_query_transformations_include_original_script_variants():
    variants = IdarrRunner._query_transformations("Spider-Man+No_Way_Home")

    assert "Spider-Man+No_Way_Home" in variants
    assert "Spider Man+No_Way_Home" in variants
    assert "Spider-Man+No Way Home" in variants
    assert "Spider:Man+No_Way_Home" in variants
    assert "Spider-Man+No:Way:Home" in variants
    assert "Spider\\Man+No_Way_Home" in variants
    assert "Spider-Man\\No_Way_Home" in variants
    assert "Spider-Man/No_Way_Home" in variants


def test_idarr_runner_sends_a_tmdb_read_with_the_key_and_its_timeout(monkeypatch):
    asked = []

    class _Answer:
        status_code = 200

        def raise_for_status(self):
            return None

        def json(self):
            return {"id": 603}

    monkeypatch.setattr("services.idarr_runner.requests.get", lambda url, params=None, timeout=None: asked.append((url, params, timeout)) or _Answer())

    assert IdarrRunner._tmdb_get_json(path="/movie/603", api_key="fake-key", params={"language": "en-US"}) == {"id": 603}
    assert asked == [("https://api.themoviedb.org/3/movie/603", {"language": "en-US", "api_key": "fake-key"}, 20)]


def test_idarr_runner_asks_for_a_titles_other_ids_under_the_kind_tmdb_has_it_as(monkeypatch):
    asked = []

    class _Answer:
        status_code = 200

        def raise_for_status(self):
            return None

        def json(self):
            return {"imdb_id": "tt0944947", "tvdb_id": 121361}

    monkeypatch.setattr("services.idarr_runner.requests.get", lambda url, params=None, timeout=None: asked.append((url, params, timeout)) or _Answer())

    assert IdarrRunner._tmdb_external_ids(api_key="k", tmdb_id=1399, asset_type="show") == {"imdb_id": "tt0944947", "tvdb_id": 121361}
    assert IdarrRunner._tmdb_external_ids(api_key="k", tmdb_id=603, asset_type="movie") == {"imdb_id": "tt0944947", "tvdb_id": 121361}
    # A collection has none, and TMDB is not asked
    assert IdarrRunner._tmdb_external_ids(api_key="k", tmdb_id=10, asset_type="collection") == {}
    assert asked == [
        ("https://api.themoviedb.org/3/tv/1399/external_ids", {"api_key": "k"}, 20),
        ("https://api.themoviedb.org/3/movie/603/external_ids", {"api_key": "k"}, 20),
    ]


def test_idarr_runner_searches_a_kind_by_title_and_narrows_a_movie_or_a_show_to_the_year(test_db, monkeypatch):
    class _Answer:
        status_code = 200

        def raise_for_status(self):
            return None

        def json(self):
            return {"results": [{"id": 1, "title": "Heat", "name": "Heat", "release_date": "1995-12-15", "first_air_date": "2022-09-21"}]}

    cases = [  # the kind and year of the file -> the search asked, and how it names the year
        ("movie", 1995, "/search/movie", {"year": 1995}),
        ("show", 2022, "/search/tv", {"first_air_date_year": 2022}),
        ("movie", None, "/search/movie", {}),
        ("collection", 1995, "/search/collection", {}),  # a collection is never narrowed to a year
    ]
    for asset_type, year, path, year_param in cases:
        asked = []
        monkeypatch.setattr("services.idarr_runner.requests.get", lambda url, params=None, timeout=None: asked.append((url, params, timeout)) or _Answer())
        IdarrRunner(test_db)._tmdb_search(api_key="k", title="Heat", asset_type=asset_type, year=year)
        searches = [request for request in asked if "/search/" in request[0]]  # a hit's other names may be asked for after
        assert searches[0] == (f"https://api.themoviedb.org/3{path}", {"api_key": "k", "query": "Heat", "include_adult": False, **year_param}, 20)
        assert all(url == searches[0][0] and set(params) == set(searches[0][1]) for url, params, _timeout in searches)


# ---------------------------------------------------------------- how a run asks TMDB again

class _TmdbReply:
    """TMDB's answer as the requests library hands it over."""

    def __init__(self, status=200, body=None, headers=None, readable=True):
        self.status_code, self._body, self.headers, self._readable = status, body, headers or {}, readable

    def raise_for_status(self):
        if self.status_code >= 400:
            import requests

            raise requests.HTTPError(f"{self.status_code} Error", response=self)

    def json(self):
        if not self._readable:
            import requests

            raise requests.exceptions.JSONDecodeError("Expecting value", "", 0)
        return self._body


def _tmdb_replies(monkeypatch, *replies):
    """TMDB answers with these in turn (an exception is raised). Returns the sends made and the pauses taken; the run's failure count starts at zero."""
    left, sends, pauses = list(replies), [], []

    def fake_get(url, params=None, timeout=None):
        sends.append(url)
        reply = left.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    monkeypatch.setattr("services.idarr_runner.requests.get", fake_get)
    monkeypatch.setattr("requests.Session.get", lambda self, url, params=None, timeout=None: fake_get(url, params, timeout))  # a kept connection answers the same
    monkeypatch.setattr("core.rate_limiter.tmdb_bucket.acquire", lambda: None)  # its own waits are not the pauses looked at here
    monkeypatch.setattr("services.idarr_runner.time.sleep", pauses.append)
    monkeypatch.setattr(IdarrRunner, "_tmdb_consecutive_failures", 0)
    monkeypatch.setattr(IdarrRunner, "_tmdb_last_failure_reason", "")
    return sends, pauses


def _tmdb_failures():
    return IdarrRunner._tmdb_consecutive_failures, IdarrRunner._tmdb_last_failure_reason


def _tmdb_fails_with(monkeypatch, *replies, **asked):
    """The text of the failure a read ends in, with the sends made and the pauses taken."""
    import pytest

    sends, pauses = _tmdb_replies(monkeypatch, *replies)
    with pytest.raises(Exception) as caught:
        IdarrRunner._tmdb_get_json(path="/movie/603", api_key="k", **asked)
    return str(caught.value), len(sends), pauses


def test_idarr_runner_asks_tmdb_again_after_an_outage_and_goes_on(monkeypatch):
    import requests

    outages = (requests.exceptions.ReadTimeout("timed out"), requests.ConnectionError("down"),
               _TmdbReply(500), _TmdbReply(502), _TmdbReply(503), _TmdbReply(504), _TmdbReply(429))
    for outage in outages:
        sends, pauses = _tmdb_replies(monkeypatch, outage, outage, _TmdbReply(body={"id": 603}))
        assert IdarrRunner._tmdb_get_json(path="/movie/603", api_key="k") == {"id": 603}
        assert len(sends) == 3 and pauses == [0.5, 1.0] and _tmdb_failures() == (0, "")


def test_idarr_runner_gives_up_on_tmdb_after_three_tries_and_counts_the_failure(monkeypatch):
    import requests

    for outage, text, reason in (
        (requests.exceptions.ReadTimeout("timed out"), "timed out", "TMDB timed out"),
        (requests.ConnectionError("down"), "down", "couldn't reach TMDB (network/DNS)"),
        (_TmdbReply(503), "503 Error", "TMDB returned HTTP 503"),
    ):
        assert _tmdb_fails_with(monkeypatch, outage, outage, outage) == (text, 3, [0.5, 1.0])
        assert _tmdb_failures() == (1, reason)


def test_idarr_runner_does_not_ask_again_for_an_answer_that_will_not_change(monkeypatch):
    for status in (400, 401, 404):
        assert _tmdb_fails_with(monkeypatch, _TmdbReply(status)) == (f"{status} Error", 1, [])
        assert _tmdb_failures() == (1, f"TMDB returned HTTP {status}")


def test_idarr_runner_takes_a_404_as_no_such_title_where_it_is_told_to(monkeypatch):
    sends, pauses = _tmdb_replies(monkeypatch, _TmdbReply(404))
    monkeypatch.setattr(IdarrRunner, "_tmdb_consecutive_failures", 3)
    assert IdarrRunner._tmdb_get_json(path="/movie/603", api_key="k", allow_404=True) is None
    assert len(sends) == 1 and pauses == [] and IdarrRunner._tmdb_consecutive_failures == 0  # TMDB answered, so it is up


def test_idarr_runner_waits_as_long_as_tmdb_asks_while_it_stays_busy(monkeypatch):
    told = _TmdbReply(429, headers={"Retry-After": "7"})
    unclear = _TmdbReply(429, headers={"Retry-After": "soon"})
    sends, pauses = _tmdb_replies(monkeypatch, told, told, told, unclear, unclear, unclear, _TmdbReply(429), _TmdbReply(429), _TmdbReply(429), _TmdbReply(body={"id": 603}))
    assert IdarrRunner._tmdb_get_json(path="/movie/603", api_key="k") == {"id": 603}
    assert len(sends) == 10 and pauses == [0.5, 1.0, 7.0, 0.5, 1.0, 1.0, 0.5, 1.0, 1.0] and _tmdb_failures() == (0, "")


def test_idarr_runner_leaves_other_trouble_to_its_caller_without_counting_it(monkeypatch):
    import requests

    assert _tmdb_fails_with(monkeypatch, requests.exceptions.ChunkedEncodingError("cut off")) == ("cut off", 1, [])
    assert _tmdb_failures() == (0, "")
    assert _tmdb_fails_with(monkeypatch, _TmdbReply(readable=False)) == ("Expecting value: line 1 column 1 (char 0)", 1, [])
    assert _tmdb_failures() == (0, "")


def test_idarr_runner_reads_an_answer_that_is_not_an_object_as_empty(monkeypatch):
    _tmdb_replies(monkeypatch, _TmdbReply(body=["a"]))
    monkeypatch.setattr(IdarrRunner, "_tmdb_consecutive_failures", 2)
    assert IdarrRunner._tmdb_get_json(path="/movie/603", api_key="k") == {}
    assert IdarrRunner._tmdb_consecutive_failures == 0


def test_idarr_runner_keeps_the_tmdb_key_out_of_the_warning_for_a_title_it_could_not_look_up(test_db, monkeypatch):
    import requests

    class _Refused(_TmdbReply):
        def raise_for_status(self):
            raise requests.HTTPError("403 Error for url: https://api.themoviedb.org/3/search/tv?api_key=fake-api-key&query=1883", response=self)

    said = []
    sends, _pauses = _tmdb_replies(monkeypatch, _Refused(403))
    monkeypatch.setattr("services.idarr_runner.log_warning", lambda tag, text: said.append(text))
    assets = [{"file_path": Path("/tmp/1883 (2021).jpg"), "title": "1883", "year": 2021, "type": "show",
               "tmdb_id": None, "tvdb_id": None, "imdb_id": None, "has_id": False}]
    stats, _details = IdarrRunner(test_db)._enrich_assets_with_tmdb(assets, "fake-api-key", frequency_days=30, tvdb_frequency=7)
    assert stats["errors"] == 1 and len(sends) == 1
    assert [text for text in said if text.startswith("TMDB enrichment failed")] == [
        "TMDB enrichment failed for '1883': 403 Error for url: https://api.themoviedb.org/3/search/tv?api_key=***&query=1883"]


def test_idarr_runner_looks_a_title_up_over_the_connection_it_keeps_open(test_db, monkeypatch):
    over_kept = []

    def kept_get(self, url, params=None, timeout=None):
        over_kept.append(url)
        return _TmdbReply(403)

    monkeypatch.setattr("services.idarr_runner.requests.get", lambda *args, **kwargs: pytest.fail("a new connection was opened"))
    monkeypatch.setattr("requests.Session.get", kept_get)
    monkeypatch.setattr("core.rate_limiter.tmdb_bucket.acquire", lambda: None)
    assets = [{"file_path": Path("/tmp/1883 (2021).jpg"), "title": "1883", "year": 2021, "type": "show",
               "tmdb_id": None, "tvdb_id": None, "imdb_id": None, "has_id": False}]
    stats, _details = IdarrRunner(test_db)._enrich_assets_with_tmdb(assets, "fake-api-key", frequency_days=30, tvdb_frequency=7)
    assert stats["errors"] == 1 and over_kept == ["https://api.themoviedb.org/3/search/tv"]
