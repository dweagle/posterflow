"""Tests for util/posters/match.py"""
from util.posters.index import build_search_index, create_new_empty_index
from util.posters.match import (
    COLLECTION_ID,
    ID_CONFLICT,
    NO_SHARED_ID,
    YEAR_MISMATCH,
    compare_strings,
    collection_title_variants,
    handle_series_match,
    is_match,
    match_assets_to_media,
    tmdb_collections_named,
)


# ---------------------------------------------------------------------------
# compare_strings
# ---------------------------------------------------------------------------

class TestCompareStrings:
    def test_exact_match(self):
        assert compare_strings("Inception", "Inception") is True

    def test_case_insensitive(self):
        assert compare_strings("inception", "INCEPTION") is True

    def test_punctuation_stripped(self):
        assert compare_strings("Spider-Man: No Way Home", "SpiderMan No Way Home") is True

    def test_different_strings(self):
        assert compare_strings("Avatar", "Inception") is False

    def test_empty_strings(self):
        assert compare_strings("", "") is True

    def test_one_empty(self):
        assert compare_strings("Avatar", "") is False


# ---------------------------------------------------------------------------
# collection_title_variants
# ---------------------------------------------------------------------------

class TestCollectionTitleVariants:
    def test_title_with_collection_suffix_strips_it(self):
        variants = collection_title_variants("Avengers Collection")
        assert "Avengers Collection" in variants
        assert "Avengers" in variants

    def test_title_with_collections_suffix_strips_it(self):
        variants = collection_title_variants("Marvel Collections")
        assert "Marvel Collections" in variants
        assert "Marvel" in variants

    def test_title_without_suffix_adds_collection(self):
        variants = collection_title_variants("Avengers")
        assert "Avengers" in variants
        assert "Avengers Collection" in variants

    def test_empty_string_does_not_raise(self):
        variants = collection_title_variants("")
        assert isinstance(variants, list)

    def test_case_insensitive_suffix_check(self):
        # suffix matching should be case-insensitive
        variants = collection_title_variants("Avengers collection")
        assert "Avengers" in variants


# ---------------------------------------------------------------------------
# tmdb_collections_named
# ---------------------------------------------------------------------------

class TestTmdbCollectionsNamed:
    def test_plex_plain_title_matches_tmdb_collection_suffix(self):
        # Plex names it "Star Wars"; TMDB always uses "X Collection".
        results = [{"id": 10, "name": "Star Wars Collection", "poster_path": "/a.jpg"}]
        assert tmdb_collections_named("Star Wars", results) == results

    def test_plex_collection_suffix_matches(self):
        results = [{"id": 404, "name": "John Wick Collection", "poster_path": "/jw.jpg"}]
        assert tmdb_collections_named("John Wick Collection", results) == results

    def test_picks_exact_match_among_several(self):
        results = [
            {"id": 1, "name": "The Avengers (1998) Collection"},
            {"id": 2, "name": "The Avengers Collection"},
        ]
        assert [found["id"] for found in tmdb_collections_named("The Avengers", results)] == [2]

    def test_every_collection_under_the_name_is_returned(self):
        # In zh-CN this is both "The Mummy (Universal) Collection" and "The Mummy Collection"
        results = [
            {"id": 221544, "name": "木乃伊（系列）"},
            {"id": 1733, "name": "木乃伊（系列）"},
            {"id": 138965, "name": "木乃伊（Hammer系列）"},
        ]
        assert [found["id"] for found in tmdb_collections_named("木乃伊（系列）", results)] == [221544, 1733]

    def test_no_match_returns_nothing(self):
        results = [{"id": 99, "name": "Star Wars Collection"}]
        assert tmdb_collections_named("My Favorite Movies", results) == []

    def test_empty_results_returns_nothing(self):
        assert tmdb_collections_named("Star Wars", []) == []

    def test_empty_title_returns_nothing(self):
        assert tmdb_collections_named("", [{"id": 1, "name": "Star Wars Collection"}]) == []

    def test_falls_back_to_original_name(self):
        results = [{"id": 7, "original_name": "James Bond Collection"}]
        assert tmdb_collections_named("James Bond", results) == results


# ---------------------------------------------------------------------------
# is_match
# ---------------------------------------------------------------------------

class TestIsMatchByIds:
    """When both asset and media carry numeric IDs, matching should be ID-only."""

    def _base_asset(self, **kwargs):
        return {"title": "Generic", "tmdb_id": 1, "normalized_title": "generic", **kwargs}

    def _base_media(self, **kwargs):
        return {"title": "Generic", "tmdb_id": 1, "normalized_title": "generic", **kwargs}

    def test_matches_by_tmdb_id(self):
        asset = self._base_asset(tmdb_id=27205)
        media = self._base_media(tmdb_id=27205)
        matched, reason = is_match(asset, media)
        assert matched is True
        assert "tmdb_id" in reason

    def test_no_match_when_tmdb_ids_differ(self):
        asset = self._base_asset(tmdb_id=27205)
        media = self._base_media(tmdb_id=99999)
        matched, _ = is_match(asset, media)
        assert matched is False

    def test_tv_artwork_never_tmdb_matches_a_movie(self):
        """TMDB movie and TV ids are separate namespaces: movie 114478 is Starship Troopers
        Invasion, tv 114478 is Star Wars Visions. A type-less artwork box carrying a tvdb id
        is TV, so its tmdb must not match the movie."""
        artwork = self._base_asset(title="Star Wars Visions", normalized_title="starwarsvisions",
                                   tmdb_id=114478, tvdb_id=393190, imdb_id="tt13622982", type=None)
        movie = self._base_media(title="Starship Troopers Invasion", normalized_title="starshiptroopersinvasion",
                                 tmdb_id=114478, imdb_id="tt2085930", type="movies", year=2012)
        matched, _ = is_match(artwork, movie)
        assert matched is False

        series = self._base_media(title="Star Wars Visions", normalized_title="starwarsvisions",
                                  tmdb_id=None, tvdb_id=393190, type="shows", year=2021)
        matched, reason = is_match(artwork, series)
        assert matched is True
        assert "tvdb_id" in reason

    def test_tvdbless_artwork_still_tmdb_matches_a_movie(self):
        """No tvdb id on the artwork means its namespace is unknown — keep matching movies."""
        artwork = self._base_asset(tmdb_id=2567, imdb_id="tt0338751", type=None)
        movie = self._base_media(tmdb_id=2567, type="movies")
        matched, reason = is_match(artwork, movie)
        assert matched is True
        assert "tmdb_id" in reason

    def test_matches_by_tvdb_id(self):
        asset = {"title": "A", "tvdb_id": 888, "normalized_title": "a"}
        media = {"title": "A", "tvdb_id": 888, "normalized_title": "a"}
        matched, reason = is_match(asset, media)
        assert matched is True
        assert "tvdb_id" in reason

    def test_series_matches_by_tmdb_id_ref(self):
        # Sonarr series carry tmdb on tmdb_id_ref (kept off search_matches). A
        # tmdb-tagged series poster with no tvdb should still match on it, even
        # when tvdb/imdb disagree.
        asset = {"title": "A", "type": "shows", "tmdb_id": 302228, "normalized_title": "a"}
        media = {"title": "A", "type": "shows", "tvdb_id": 479385,
                 "tmdb_id_ref": 302228, "imdb_id": "tt42028933", "normalized_title": "a"}
        matched, reason = is_match(asset, media)
        assert matched is True
        assert "tmdb_id" in reason

    def test_collection_does_not_match_by_tmdb_id_ref(self):
        # Collections also carry tmdb on tmdb_id_ref but must stay off the matcher,
        # so a same-numbered movie poster must not match a collection.
        asset = {"title": "A", "type": "movies", "tmdb_id": 302228, "normalized_title": "a"}
        media = {"title": "A", "type": "collections", "tvdb_id": 999,
                 "tmdb_id_ref": 302228, "normalized_title": "a"}
        matched, _ = is_match(asset, media)
        assert matched is False

    def test_matches_by_imdb_id(self):
        asset = {"title": "A", "imdb_id": "tt1234567", "normalized_title": "a"}
        media = {"title": "A", "imdb_id": "tt1234567", "normalized_title": "a"}
        matched, reason = is_match(asset, media)
        assert matched is True
        assert "imdb_id" in reason

    def test_imdb_id_without_tt_prefix_not_used(self):
        # imdb_id without "tt" prefix is not considered a valid ID
        asset = {"title": "A", "imdb_id": "1234567", "normalized_title": "a"}
        media = {"title": "A", "imdb_id": "1234567", "normalized_title": "a"}
        # Both lack valid IDs → falls through to title matching
        matched, reason = is_match(asset, media)
        # Should still match by title
        assert matched is True


class TestIsMatchByTitle:
    """Fallback title matching when IDs are absent."""

    def test_exact_title_match(self):
        asset = {"title": "Inception", "normalized_title": "inception"}
        media = {"title": "Inception", "normalized_title": "inception"}
        matched, reason = is_match(asset, media)
        assert matched is True
        assert "title" in reason

    def test_normalized_title_match(self):
        asset = {"title": "The Dark Knight", "normalized_title": "darkknight"}
        media = {"title": "The Dark Knight", "normalized_title": "darkknight"}
        matched, reason = is_match(asset, media)
        assert matched is True

    def test_no_match_different_titles(self):
        asset = {"title": "Avatar", "normalized_title": "avatar"}
        media = {"title": "Inception", "normalized_title": "inception"}
        matched, _ = is_match(asset, media)
        assert matched is False

    def test_year_mismatch_blocks_title_match(self):
        asset = {"title": "Avatar", "normalized_title": "avatar", "year": 2009}
        media = {"title": "Avatar", "normalized_title": "avatar", "year": 2022}
        matched, _ = is_match(asset, media)
        assert matched is False

    def test_matching_years_allows_title_match(self):
        asset = {"title": "Avatar", "normalized_title": "avatar", "year": 2009}
        media = {"title": "Avatar", "normalized_title": "avatar", "year": 2009}
        matched, _ = is_match(asset, media)
        assert matched is True

    def test_no_years_on_either_side_still_matches(self):
        asset = {"title": "Avatar", "normalized_title": "avatar"}
        media = {"title": "Avatar", "normalized_title": "avatar"}
        matched, _ = is_match(asset, media)
        assert matched is True


class TestIsMatchUnknownYear:
    """*arr returns year 0 when a release year is unknown (unaired/unannounced).

    A 0 must be treated as "no year", not a literal year. The driving case: the
    renamer copies a poster into "Title"/poster.jpg, which re-scans with no year;
    that yearless asset must still match the year-0 media or Asset Cleanup orphans
    and deletes the folder every run while the renamer recreates it (rename loop).
    The folder year parsed from a stale/guessed *arr path must likewise not
    validate a fuzzy title match. ID matches are unaffected.
    """

    def test_zero_year_matches_rescanned_yearless_folder(self):
        # Regression: 'The Savant' has no year in Sonarr (year=0). The copied
        # poster.jpg/Season01.jpg folder re-scans with no year and no IDs; it must
        # still match the live show so cleanup keeps it instead of looping.
        rescanned = {"title": "The Savant", "normalized_title": "thesavant", "season_numbers": [1]}
        media = {
            "title": "The Savant",
            "normalized_title": "thesavant",
            "year": 0,
            "tvdb_id": 432966,
            "folder": "/tv/The Savant",
        }
        matched, _ = is_match(rescanned, media)
        assert matched is True

    def test_zero_year_does_not_match_via_stale_folder_year(self):
        asset = {"title": "Some Show", "normalized_title": "someshow", "year": 2019}
        media = {
            "title": "Some Show",
            "normalized_title": "someshow",
            "year": 0,
            "tvdb_id": 12345,
            "folder": "/tv/Some Show (2019)",
        }
        matched, _ = is_match(asset, media)
        assert matched is False

    def test_zero_year_still_matches_by_id(self):
        asset = {"title": "Some Show", "normalized_title": "someshow", "year": 2019, "tvdb_id": 12345}
        media = {
            "title": "Some Show",
            "normalized_title": "someshow",
            "year": 0,
            "tvdb_id": 12345,
            "folder": "/tv/Some Show (2019)",
        }
        matched, reason = is_match(asset, media)
        assert matched is True
        assert "tvdb_id" in reason

    def test_zero_year_matches_yearless_poster_by_title(self):
        # No year conflict on either side — an unambiguously-titled poster still resolves.
        asset = {"title": "Some Show", "normalized_title": "someshow"}
        media = {"title": "Some Show", "normalized_title": "someshow", "year": 0}
        matched, _ = is_match(asset, media)
        assert matched is True


class TestIsMatchStrictFolder:
    def test_strict_folder_match_by_media_folder(self):
        asset = {"media_folder": "/media/movies/Avatar (2009)", "year": 2009}
        media = {"folder": "/media/movies/Avatar (2009)", "year": 2009}
        matched, reason = is_match(asset, media, strict_folder_match=True)
        assert matched is True
        assert "folder" in reason

    def test_strict_folder_no_match_when_folders_differ(self):
        asset = {"media_folder": "/media/movies/Inception", "year": 2010}
        media = {"folder": "/media/movies/Avatar", "year": 2009}
        matched, _ = is_match(asset, media, strict_folder_match=True)
        assert matched is False


class TestIsMatchNormalizedFolder:
    """Fallback: asset normalized title matches the basename of media's on-disk folder."""

    def test_ampersand_title_matches_and_folder(self):
        # Radarr title uses "&" but the on-disk folder Radarr creates uses "and"
        # e.g. media title: "Cloak & Dagger", folder basename: "Cloak and Dagger (1984)"
        asset = {"title": "Cloak and Dagger", "normalized_title": "cloakanddagger", "year": 1984}
        media = {
            "title": "Cloak & Dagger",
            "normalized_title": "cloakanddagger",
            "folder": "/media/movies/Cloak and Dagger (1984)",
            "year": 1984,
        }
        matched, reason = is_match(asset, media)
        assert matched is True

    def test_normalized_folder_fallback_fires(self):
        # Asset title matches folder basename but not media title directly.
        # normalized_folder_title is only extracted when the folder contains "(YYYY)",
        # and year_matches() requires the asset year to match the folder year.
        asset = {"title": "Example Folder Title", "normalized_title": "examplefoldertitle", "year": 2020}
        media = {
            "title": "Example - Different Title",
            "normalized_title": "exampledifferenttitle",
            "folder": "/media/movies/Example Folder Title (2020)",
        }
        matched, reason = is_match(asset, media)
        assert matched is True
        assert "folder" in reason


# ---------------------------------------------------------------------------
# id-lock near miss (NO_SHARED_ID)
# ---------------------------------------------------------------------------

class TestNoSharedId:
    """The id lock skips the title fallback, so a title-agreeing pair with no shared id
    is reported rather than dropped silently."""

    def _series(self, **ids):
        base = {"type": "shows", "title": "RIPLEY", "year": 2024,
                "normalized_title": "ripley", "tmdb_id": None, "tvdb_id": None, "imdb_id": None}
        return {**base, **ids}

    def test_imdb_only_poster_vs_tvdb_only_library_is_near_miss(self):
        asset = self._series(imdb_id="tt11016042", files=["/p/RIPLEY (2024) {imdb-tt11016042}.jpg"])
        media = self._series(tvdb_id=372727)
        matched, reason = is_match(asset, media)
        assert matched is False
        assert reason == NO_SHARED_ID

    def test_shared_imdb_matches(self):
        # His case: the folder imdb came from Sonarr, so it agrees and must not warn.
        asset = self._series(imdb_id="tt11016042")
        media = self._series(tvdb_id=372727, imdb_id="tt11016042")
        matched, reason = is_match(asset, media)
        assert matched is True
        assert reason == "by imdb_id"

    def test_different_titles_are_not_near_miss(self):
        asset = self._series(title="Ripley Under Ground", normalized_title="ripleyunderground",
                             imdb_id="tt0219171")
        media = self._series(tvdb_id=372727)
        matched, reason = is_match(asset, media)
        assert matched is False
        assert reason == ""

    def _run_capturing_logs(self, asset, media):
        """Run a match, returning (result, logged_text). Logging is loguru, which neither
        propagates to caplog nor flushes through capfd, so attach a sink directly."""
        from loguru import logger

        index = create_new_empty_index()
        build_search_index(index, asset["title"], asset)

        messages: list = []
        sink_id = logger.add(messages.append, level="WARNING")
        try:
            result = match_assets_to_media({"shows": [media]}, index)
        finally:
            logger.remove(sink_id)
        return result, "".join(messages)

    def test_near_miss_reported_and_item_unmatched(self):
        asset = self._series(imdb_id="tt11016042", files=["/p/RIPLEY (2024) {imdb-tt11016042}.jpg"])
        media = self._series(tvdb_id=372727)

        result, logged = self._run_capturing_logs(asset, media)

        assert result["shows"] == []
        assert "share no id" in logged
        assert "{imdb-tt11016042}" in logged          # poster side
        assert "{tvdb-372727}" in logged              # library side
        assert "RIPLEY (2024) {imdb-tt11016042}.jpg" in logged

    def test_shared_imdb_produces_no_warning(self):
        # Regression: Sonarr-named "{imdb-...}" folders match and must stay silent.
        asset = self._series(imdb_id="tt11016042", files=["/p/RIPLEY (2024) {imdb-tt11016042}.jpg"])
        media = self._series(tvdb_id=372727, imdb_id="tt11016042")

        result, logged = self._run_capturing_logs(asset, media)

        assert len(result["shows"]) == 1
        assert "share no id" not in logged


# ---------------------------------------------------------------------------
# collection tmdb_id_ref: usable by artwork, not by posters
# ---------------------------------------------------------------------------

class TestCollectionRefIsArtworkOnly:
    """A collection's tmdb sits on tmdb_id_ref so collection POSTERS stay title-matched.
    Artwork (a type-less asset) may use it: its filename carries the id and its title
    deliberately won't fuzzy-match ("Naked Gun" vs "The Naked Gun Collection")."""

    def _media(self):
        return {"type": "collections", "title": "Naked Gun", "tmdb_id_ref": 37139,
                "folder": "Naked Gun", "normalized_title": "nakedgun"}

    def _asset(self, asset_type):
        return {"type": asset_type, "title": "The Naked Gun Collection", "year": None,
                "tmdb_id": 37139, "tvdb_id": None, "imdb_id": None,
                "normalized_title": "thenakedguncollection"}

    def test_artwork_matches_the_collection_by_ref(self):
        matched, reason = is_match(self._asset(None), self._media())
        assert matched is True
        assert reason == "by tmdb_id"

    def test_collection_poster_does_not_match_by_ref(self):
        # A typed asset must NOT reach the id branch off tmdb_id_ref — otherwise the id lock
        # engages for collections and their title fallback stops running.
        matched, _ = is_match(self._asset("collections"), self._media())
        assert matched is False

    def test_collection_poster_still_matches_by_title(self):
        asset = self._asset("collections")
        asset["title"] = "Naked Gun"
        asset["normalized_title"] = "nakedgun"
        asset["tmdb_id"] = None
        matched, _ = is_match(asset, self._media())
        assert matched is True

    def test_disagreeing_ref_falls_back_to_titles(self):
        """The Jungle Book loop: enrichment stored a different collection ref than the artwork's
        tmdb. The ref is a hint, not a lock — titles must still get their say, or cleanup's
        artwork-only pass rejects what the renamer's typed-box pass title-matched and placed."""
        media = {"type": "collections", "title": "The Jungle Book", "tmdb_id_ref": 12345,
                 "folder": "The Jungle Book", "normalized_title": "thejunglebook",
                 "alternate_titles": ["The Jungle Book Collection"]}
        artwork = {"type": None, "title": "The Jungle Book Collection", "year": None,
                   "tmdb_id": 97459, "tvdb_id": None, "imdb_id": None,
                   "normalized_title": "thejunglebookcollection"}
        matched, reason = is_match(artwork, media)
        assert matched is True
        assert "alternate title" in reason


# ---------------------------------------------------------------------------
# a collection is matched by name first, by its own TMDB id after
# ---------------------------------------------------------------------------

class TestCollectionIdIsTheFallback:
    """A library in another language names a collection "Harry Potter Filmreihe" where the
    drives have "Harry Potter Collection". When no name fits, an asset that carries the
    collection's own TMDB id is taken."""

    def _media(self, **extra):
        return {"type": "collections", "title": "Harry Potter Filmreihe", "year": None, "tmdb_id_ref": 1241,
                "folder": "Harry Potter Filmreihe", "normalized_title": "harrypotterfilmreihe", **extra}

    def _asset(self, title, asset_type="collections", tmdb_id=1241, year=None):
        return {"type": asset_type, "title": title, "year": year, "tmdb_id": tmdb_id, "tvdb_id": None, "imdb_id": None,
                "normalized_title": title.replace(" ", "").lower(), "files": [f"/p/{title}.jpg"]}

    def _match(self, media, *assets, **options):
        index = create_new_empty_index()
        for asset in assets:
            build_search_index(index, asset["title"], asset)
        return match_assets_to_media({"collections": [media]}, index, **options)["collections"]

    def test_a_poster_under_another_name_is_matched_by_the_collections_id(self):
        matched = self._match(self._media(), self._asset("Wizarding World"))
        assert [(m["files"], m["match_reason"]) for m in matched] == [(["/p/Wizarding World.jpg"], COLLECTION_ID)]

    def test_a_name_that_fits_is_taken_before_the_id(self):
        by_id, by_name = self._asset("Wizarding World"), self._asset("Harry Potter Filmreihe", tmdb_id=None)
        matched = self._match(self._media(), by_id, by_name)
        assert [(m["files"], m["match_reason"]) for m in matched] == [(["/p/Harry Potter Filmreihe.jpg"], "by exact title")]

    def test_the_shared_matcher_itself_still_matches_a_collection_poster_by_name_only(self):
        assert is_match(self._asset("Wizarding World"), self._media()) == (False, "")

    def test_a_movie_with_the_same_number_is_not_the_collection(self):
        # TMDB numbers movies and collections apart: movie 1241 is another title altogether
        assert self._match(self._media(), self._asset("Wizarding World", asset_type="movies", year=2001)) == []

    def test_artwork_with_no_year_is_matched_by_the_collections_id(self):
        # The rename pass sees a collection's artwork inside its poster's box, the cleanup pass
        # sees it alone and type-less: both have to find it, or cleanup prunes what was placed
        matched = self._match(self._media(), self._asset("Wizarding World", asset_type=None))
        assert [m["match_reason"] for m in matched] == [COLLECTION_ID]

    def test_artwork_with_a_year_is_a_movies_and_is_left(self):
        assert self._match(self._media(), self._asset("Wizarding World", asset_type=None, year=2001)) == []

    def test_a_collection_with_no_id_is_matched_by_name_only(self):
        media = self._media()
        del media["tmdb_id_ref"]
        assert self._match(media, self._asset("Wizarding World")) == []

    def test_a_strict_folder_match_takes_no_id(self):
        assert self._match(self._media(), self._asset("Wizarding World"), strict_folder_match=True) == []


# ---------------------------------------------------------------------------
# season pruning keeps files and slots in step
# ---------------------------------------------------------------------------

class TestHandleSeriesMatchPrunesSlots:
    """files and slots must agree after a match, so walking either places the same seasons."""

    def _series_box(self):
        from util.data.construct import create_series
        return create_series(
            title="Show", year=2020, tmdb_id=None, tvdb_id=99, imdb_id=None,
            normalized_title="show",
            files=[f"/d/Show (2020){s}.jpg" for s in ("", " - Season 01", " - Season 02")],
            parent_folder="/d/Show (2020)",
        )

    def test_slots_lose_the_seasons_files_lose(self):
        box = self._series_box()
        handle_series_match(box, [1], box["season_numbers"])
        assert sorted(box["slots"]["seasons"]) == [1]
        assert not any("Season 02" in f for f in box["files"])

    def test_kept_seasons_survive_in_both(self):
        box = self._series_box()
        handle_series_match(box, [1, 2], box["season_numbers"])
        assert sorted(box["slots"]["seasons"]) == [1, 2]
        assert len(box["files"]) == 3

    def test_poster_slot_is_untouched_by_pruning(self):
        box = self._series_box()
        handle_series_match(box, [], box["season_numbers"])
        assert box["slots"]["seasons"] == {}
        assert box["slots"]["poster"] == "/d/Show (2020).jpg"


# ---------------------------------------------------------------------------
# year near miss (YEAR_MISMATCH)
# ---------------------------------------------------------------------------

class TestYearMismatch(TestNoSharedId):
    """A title agreed but no year lined up. Usually the *arr path lacks "(year)", so
    folder_year can't corroborate and every title criterion dies."""

    def test_yearless_poster_vs_dated_library_is_near_miss(self):
        asset = self._series(year=None, files=["/p/RIPLEY.jpg"])
        media = self._series(folder="/tv/RIPLEY")
        matched, reason = is_match(asset, media)
        assert matched is False
        assert reason == YEAR_MISMATCH

    def test_matching_year_is_not_near_miss(self):
        asset = self._series(files=["/p/RIPLEY (2024).jpg"])
        media = self._series(folder="/tv/RIPLEY (2024)")
        matched, reason = is_match(asset, media)
        assert matched is True

    def test_dated_arr_folder_rescues_a_stale_primary_year(self):
        # folder_year is a third chance: the *arr "year" field disagrees but the path agrees.
        asset = self._series(year=2024)
        media = self._series(year=2023, folder="/tv/RIPLEY (2024)")
        matched, reason = is_match(asset, media)
        assert matched is True

    def test_different_titles_are_not_year_near_miss(self):
        asset = self._series(title="Poirot", normalized_title="poirot", year=None)
        media = self._series(folder="/tv/RIPLEY")
        matched, reason = is_match(asset, media)
        assert matched is False
        assert reason == ""

    def test_year_near_miss_reported_with_yearless_path_note(self):
        asset = self._series(year=None, files=["/p/RIPLEY.jpg"])
        media = self._series(folder="/tv/RIPLEY")

        result, logged = self._run_capturing_logs(asset, media)

        assert result["shows"] == []
        assert "no year lined up" in logged
        assert "poster  year=None" in logged
        assert "library year=2024" in logged
        assert "library path has no (year): RIPLEY" in logged

    def test_id_match_still_wins_over_year_gap(self):
        # Regression: an id-tagged poster must match regardless of the year gap.
        asset = self._series(year=None, tvdb_id=372727, files=["/p/RIPLEY.jpg"])
        media = self._series(tvdb_id=372727, folder="/tv/RIPLEY")

        result, logged = self._run_capturing_logs(asset, media)

        assert len(result["shows"]) == 1
        assert "no year lined up" not in logged


# ---------------------------------------------------------------------------
# id conflict near miss (ID_CONFLICT)
# ---------------------------------------------------------------------------

class TestIdConflict(TestNoSharedId):
    """Title AND year agree but a shared id type disagrees — one side is mistagged
    (stale poster tag or a remapped *arr entry), so report it instead of silently
    rejecting."""

    def test_conflicting_id_with_agreeing_title_year_is_near_miss(self):
        asset = self._series(tvdb_id=111)
        media = self._series(tvdb_id=222)
        matched, reason = is_match(asset, media)
        assert matched is False
        assert reason == ID_CONFLICT

    def test_conflicting_id_with_different_year_stays_silent(self):
        # The remake case: same name, new year, new id — a genuine rejection.
        asset = self._series(tvdb_id=111, year=1999)
        media = self._series(tvdb_id=222)
        matched, reason = is_match(asset, media)
        assert matched is False
        assert reason == ""

    def test_conflict_reported_with_both_ids(self):
        asset = self._series(tvdb_id=111, files=["/p/RIPLEY (2024) {tvdb-111}.jpg"])
        media = self._series(tvdb_id=222)

        result, logged = self._run_capturing_logs(asset, media)

        assert result["shows"] == []
        assert "DIFFERENT id" in logged
        assert "{tvdb-111}" in logged                 # poster side
        assert "{tvdb-222}" in logged                 # library side
        assert "RIPLEY (2024) {tvdb-111}.jpg" in logged

    def test_all_shared_ids_disagreeing_is_silent_different_release(self):
        """Two films sharing a title (and year) but disagreeing on EVERY shared id
        namespace are different releases, not a mistag — e.g. the two 'The Damned'
        (tmdb-1059010/tt29296048 vs tmdb-850439/tt15010692). A real mistag on one
        side leaves another id agreeing, which is a match, so a multi-id total
        disagreement must reject silently instead of warning every run."""
        asset = self._series(tmdb_id=1059010, imdb_id="tt29296048")
        media = self._series(tmdb_id=850439, imdb_id="tt15010692")
        matched, reason = is_match(asset, media)
        assert matched is False
        assert reason == ""

    def test_multi_id_disagreement_not_reported(self):
        asset = self._series(
            tmdb_id=1059010, imdb_id="tt29296048",
            files=["/p/RIPLEY (2024) {tmdb-1059010} {imdb-tt29296048}.jpg"],
        )
        media = self._series(tmdb_id=850439, imdb_id="tt15010692")

        result, logged = self._run_capturing_logs(asset, media)

        assert result["shows"] == []
        assert "DIFFERENT id" not in logged

    def test_single_shared_id_conflict_still_reported(self):
        # One comparable namespace disagreeing while title+year agree must still warn
        asset = self._series(tvdb_id=111, imdb_id="tt29296048",
                             files=["/p/RIPLEY (2024) {tvdb-111}.jpg"])
        media = self._series(tvdb_id=222)

        result, logged = self._run_capturing_logs(asset, media)

        assert result["shows"] == []
        assert "DIFFERENT id" in logged
