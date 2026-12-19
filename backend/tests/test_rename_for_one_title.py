"""A rename pass for one title (a webhook, a single upload) merges only the scanned boxes that could
end in that title's groups, and ends with the very groups a merge of everything would leave it.
Which drive holds a file is told from the start of its path, with pathlib's answer."""

import copy
import itertools
import os
from pathlib import Path

import pytest

from services.artwork_scan import _asset_from_name
from services.asset_renamer import AssetRenamerService
from util.data.construct import build_slots, create_collection, create_movie, create_series
from util.data.normalization import normalize_titles
from util.posters import assets
from util.posters.assets import boxes_merged_with, get_assets_files
from util.posters.match import is_match, join_keys

# ---------------------------------------------------------------- which drive holds a file


def _pathlib_drive(path, source_priority):
    """The first source folder holding `path`, as pathlib tells it."""
    for source_dir in source_priority:
        try:
            Path(path).relative_to(source_dir)
            return source_dir
        except ValueError:
            continue
    return None


PATHS = [
    "/drives/A/Dune (2021).jpg", "/drives/A/sub/Dune (2021).jpg", "/drives/A", "/drives/A/", "/drives/AB/x.jpg", "/drives/B/x.jpg",
    "/drives/A//x.jpg", "/drives//A/x.jpg", "//drives/A/x.jpg", "/drives/A/./x.jpg", "/drives/./A/x.jpg", "/drives/A/../B/x.jpg", "/drives/A/.", "/drives/A/.hidden.jpg",
    "/drives/A/nested/deep/x.jpg", "/drives/A/nested", "/elsewhere/x.jpg", "drives/A/x.jpg", "./drives/A/x.jpg", "", "/", "/drives",
]
FOLDER_SETS = [
    ["/drives/A", "/drives/B"],
    ["/drives/A/", "/drives/B//"],
    ["/drives/A/nested", "/drives/A", "/drives/B"],
    ["/drives/A", "/drives/A/nested"],
    ["/", "/drives/A"],
    ["drives/A", "/drives/B"],
    ["//drives/A", "/drives/B"],
    ["/drives/./A", "/drives/B/../B"],
]


@pytest.mark.parametrize("folders", FOLDER_SETS)
def test_the_drive_of_a_file_is_the_one_pathlib_names(folders):
    source_priority = {folder: place for place, folder in enumerate(folders)}
    for path in PATHS:
        holder = _pathlib_drive(path, source_priority)
        assert assets._source_folder(path, source_priority) == holder, path
        assert assets.drive_rank(path, source_priority) == (len(folders) if holder is None else source_priority[holder]), path


def test_a_file_in_no_drive_is_named_by_its_parent_folder_and_ranks_last():
    source_priority = {"/drives/A": 0, "/drives/B": 1}
    assert assets._drive_of("/drives/B/Dune (2021).jpg", source_priority) == "B"
    assert assets._drive_of("/other/C/Dune (2021).jpg", source_priority) == "C"
    assert assets._drive_of("/other/C/logos/Dune (2021).png", source_priority) == "C"
    assert assets.drive_rank("/other/C/Dune (2021).jpg", source_priority) == 2
    assert assets.drive_rank("/other/C/Dune (2021).jpg", None) == 0


def test_a_plain_path_is_placed_without_pathlib(monkeypatch):
    def no_pathlib(*args, **kwargs):
        raise AssertionError("pathlib was asked")

    source_priority = {"/drives/A": 0, "/drives/B": 1}
    assets._folder_starts(tuple(source_priority))  # the folders themselves are read once, before
    monkeypatch.setattr(assets, "Path", no_pathlib)
    assert assets.drive_rank("/drives/B/Dune (2021).jpg", source_priority) == 1
    assert assets.drive_rank("/elsewhere/Dune (2021).jpg", source_priority) == 2


# ---------------------------------------------------------------- the keys two boxes of one title share


def _corpus() -> list:
    """Boxes as the scanners make them, close enough to each other to meet every way is_match has of taking two for one."""
    boxes = []
    for title, year, tmdb, imdb, folder in [
        ("The Batman", 2022, 414906, "tt1877830", "The Batman (2022)"), ("Batman", 2022, None, None, None), ("Batman", 1989, 268, None, "Batman (1989)"),
        ("Batman!", 2022, None, None, None), ("The Batman", 2022, 999, None, None), ("Dune Part Two", 2024, 693134, None, "Dune - Part Two (2024)"),
        ("Dune: Part Two", 2024, None, "tt15239678", None), ("Dune - Part Two", 2024, None, None, "Dune Part Two (2024)"), ("Alien", 1979, 348, None, None),
        ("Aliens", 1986, 679, None, None), ("Fast & Furious", 2009, 13804, None, None), ("Fast and Furious", 2009, None, None, None),
        ("Dune II", 2024, None, "tt15239678", None), ("Dune 2", 2024, None, None, "Dune Part Two (2024)"), ("Fast Furious", 2009, None, None, None),
    ]:
        boxes.append(create_movie(title=title, year=year, tmdb_id=tmdb, imdb_id=imdb, normalized_title=normalize_titles(title),
                                  files=[f"/d/{title} ({year}).jpg"], parent_folder=folder))
    for title, year, tmdb, tvdb, imdb, folder in [
        ("The Office", 2005, 2316, 73244, "tt0386676", "The Office (2005)"), ("The Office US", 2005, None, 73244, None, None),
        ("Office", 2005, None, None, None, None), ("The Office", 2001, 2996, 78107, None, "The Office (2001)"), ("Shogun", 2024, 126308, None, None, None),
        ("Shōgun", 2024, None, 392573, None, "Shōgun (2024)"), ("Dune Part Two", 2024, 693134, None, None, None),
    ]:
        boxes.append(create_series(title=title, year=year, tmdb_id=tmdb, tvdb_id=tvdb, imdb_id=imdb, normalized_title=normalize_titles(title),
                                   files=[f"/d/{title} ({year}).jpg", f"/d/{title} ({year}) - Season 01.jpg"], parent_folder=folder))
    for title, tmdb, folder in [("Batman Collection", 263, None), ("Batman", 263, "Batman Collection"), ("The Batman Collection", None, None), ("Alien Collection", 8091, None)]:
        boxes.append(create_collection(title=title, tmdb_id=tmdb, normalized_title=normalize_titles(title), files=[f"/d/{title}.jpg"], parent_folder=folder))
    for name in ["The Batman (2022) {tmdb-414906}", "Batman (2022)", "The Office (2005) {tvdb-73244}", "Shogun (2024) {imdb-tt2788316}", "Dune Part Two (2024)"]:
        boxes.append({**_asset_from_name(name), "type": None, "files": [f"/art/logos/{name}.png"], "slots": build_slots(logo=f"/art/logos/{name}.png")})
    return boxes


def test_two_boxes_taken_for_one_title_share_a_key():
    boxes, reasons = _corpus(), set()
    for one, other in itertools.permutations(boxes, 2):
        matched, reason = is_match(copy.deepcopy(one), copy.deepcopy(other))
        if matched:
            reasons.add(reason)
            assert join_keys(one) & join_keys(other), (one["title"], other["title"], reason)
    assert {"by tvdb_id", "by tmdb_id", "by imdb_id", "by exact title", "by alternate title", "by normalized title", "by normalized folder",
            "by asset alternate title", "by loose comparison"} <= reasons


ONE_WAY_ONLY = [  # (the box held, the box compared with it, the one way is_match takes them for one title)
    ({"title": "Aaa", "normalized_title": "n1"}, {"title": "Bbb", "normalized_title": "n2", "alternate_titles": ["Ccc", "Aaa"]}, "by alternate title"),
    ({"title": "Aaa", "normalized_title": "n1"}, {"title": "Bbb", "normalized_title": "n2", "folder": "Aaa"}, "by folder name"),
    ({"title": "Aaa", "normalized_title": "n1"}, {"title": "Bbb", "normalized_title": "n2", "original_title": "Aaa"}, "by original title"),
    ({"title": "Aaa", "normalized_title": "zzz", "year": 1999}, {"title": "Bbb", "normalized_title": "n2", "folder": "/media/Zzz (1999)"}, "by normalized folder"),
    ({"title": "Aaa", "normalized_title": "n1"}, {"title": "Bbb", "normalized_title": "n2", "normalized_alternate_titles": ["n3", "n1"]}, "by normalized alternate title"),
    ({"title": "Aaa", "normalized_title": "n1", "alternate_titles": ["Ccc", "Bbb"]}, {"title": "Bbb", "normalized_title": "n2"}, "by asset alternate title"),
    ({"title": "Aaa", "normalized_title": "n1", "normalized_alternate_titles": ["n3", "n2"]}, {"title": "Bbb", "normalized_title": "n2"}, "by asset normalized alternate title"),
    ({"title": "A-a a", "normalized_title": "n1"}, {"title": "aA.A", "normalized_title": "n2"}, "by loose comparison"),
    ({"title": "Aaa", "normalized_title": "N 1"}, {"title": "Bbb", "normalized_title": "n1"}, "by normalized loose comparison"),
    ({"title": "Aaa", "normalized_title": "n1", "tmdb_id": 5, "type": "shows"}, {"title": "Bbb", "normalized_title": "n2", "tmdb_id_ref": 5, "type": "shows"}, "by tmdb_id"),
]


@pytest.mark.parametrize("held, compared, way", ONE_WAY_ONLY, ids=[way for _held, _compared, way in ONE_WAY_ONLY])
def test_each_way_two_boxes_are_taken_for_one_title_gives_them_a_key_in_common(held, compared, way):
    if "folder" in compared and way == "by normalized folder":
        assert normalize_titles("Zzz") == "zzz"
    assert is_match(copy.deepcopy(held), copy.deepcopy(compared)) == (True, way)
    assert join_keys(held) & join_keys(compared)


def test_a_boxes_keys_are_its_ids_and_its_titles_read_loosely():
    box = create_series(title="The Office", year=2005, tmdb_id=2316, tvdb_id=73244, imdb_id="tt0386676", normalized_title="office",
                        files=["/d/x.jpg"], parent_folder="The Office US (2005)")
    keys = join_keys(box)
    assert {("tmdb", 2316), ("tvdb", 73244), ("imdb", "tt0386676"), ("title", "theoffice"), ("title", "office"), ("title", "theofficeus2005")} <= keys
    assert ("title", normalize_titles("The Office US").replace(" ", "")) in keys  # the title its folder gives
    assert join_keys({"title": "Solo", "normalized_title": "solo", "tmdb_id": None, "tmdb_id_ref": 77}) == {("title", "solo"), ("tmdb", 77)}


# ---------------------------------------------------------------- the narrowing


def _named(title, **more):
    return {"title": title, "normalized_title": normalize_titles(title), **more}


def test_boxes_tied_to_the_wanted_one_through_other_boxes_are_kept():
    wanted_box = _named("Shogun", tvdb_id=2)
    by_two_ids = _named("Shōgun 2024", tmdb_id=1, tvdb_id=2)
    by_one_id = _named("Shougun", tmdb_id=1)
    by_title = _named("SHOUGUN!", imdb_id="tt9")
    other = _named("Dune", tmdb_id=7, imdb_id="tt8")
    kept = boxes_merged_with([[other, by_one_id], [], [by_title, by_two_ids, wanted_box]], lambda box: box is wanted_box)
    assert kept == [[by_one_id], [], [by_title, by_two_ids, wanted_box]]
    assert kept[0][0] is by_one_id


def test_nothing_is_left_out_when_a_box_has_no_text_title():
    boxes = [[_named("Dune", tmdb_id=7)], [{"title": None, "normalized_title": "x"}]]
    assert boxes_merged_with(boxes, lambda box: False) is boxes


def _drives(tmp_path) -> list:
    """Three drives on disk: one title retitled from drive to drive, a season only the last drive has, namesakes of other years."""
    layout = {
        "A": ["The Office (2005) {tvdb-73244}.jpg", "The Office (2005) {tvdb-73244} - Season 01.jpg", "Dune (2021) {tmdb-438631}.jpg",
              "Dune (1984) {tmdb-841}.jpg", "Alien (1979) {tmdb-348}.jpg", "Batman (1989).jpg"],
        "B": ["The Office US (2005) {tvdb-73244} {imdb-tt0386676}.jpg", "The Office US (2005) {tvdb-73244} {imdb-tt0386676} - Season 02.jpg",
              "Dune (2021).jpg", "Aliens (1986) {tmdb-679}.jpg", "Batman (1989) {tmdb-268}.jpg", "The Office (2001) {tvdb-78107}.jpg"],
        "C": ["Office (2005) {imdb-tt0386676} - Season 03.jpg", "Office (2005) {imdb-tt0386676}.jpg", "Dune Part One (2021) {tmdb-438631}.jpg",
              "Alien (1979).jpg", "The Batman (2022) {tmdb-414906}.jpg", "Shogun (2024) {tvdb-392573}.jpg", "Shogun (2024) {tvdb-392573} - Season 01.jpg"],
    }
    folders = []
    for drive, names in layout.items():
        folder = tmp_path / drive
        folder.mkdir(parents=True)
        for name in names:
            (folder / name).write_bytes(b"x")
        folders.append(str(folder))
    return folders


TARGETS = [
    dict(target_media_type="show", target_title="The Office", target_year=2005, target_tmdb_id=None, target_tvdb_id=73244, target_imdb_id="tt0386676", target_season_number=3),
    dict(target_media_type="show", target_title="The Office", target_year=2005, target_tmdb_id=None, target_tvdb_id=None, target_imdb_id=None, target_season_number=1),
    dict(target_media_type="show", target_title="The Office", target_year=2001, target_tmdb_id=None, target_tvdb_id=78107, target_imdb_id=None, target_season_number=None),
    dict(target_media_type="show", target_title="Office", target_year=None, target_tmdb_id=None, target_tvdb_id=None, target_imdb_id="TT0386676 ", target_season_number=2),
    dict(target_media_type="movie", target_title="Dune", target_year=2021, target_tmdb_id=438631, target_tvdb_id=None, target_imdb_id=None, target_season_number=None),
    dict(target_media_type="movie", target_title="Dune", target_year=1984, target_tmdb_id=None, target_tvdb_id=None, target_imdb_id=None, target_season_number=None),
    dict(target_media_type="movie", target_title="Dune", target_year=None, target_tmdb_id=None, target_tvdb_id=None, target_imdb_id=None, target_season_number=None),
    dict(target_media_type="movie", target_title="Alien", target_year=1979, target_tmdb_id=348, target_tvdb_id=None, target_imdb_id=None, target_season_number=None),
    dict(target_media_type="movie", target_title="Batman", target_year=1989, target_tmdb_id=268, target_tvdb_id=None, target_imdb_id=None, target_season_number=None),
    dict(target_media_type="movie", target_title="The Batman", target_year=2022, target_tmdb_id=None, target_tvdb_id=None, target_imdb_id=None, target_season_number=None),
    dict(target_media_type="show", target_title="Shogun", target_year=2024, target_tmdb_id=None, target_tvdb_id=392573, target_imdb_id=None, target_season_number=1),
    dict(target_media_type="movie", target_title="Not On Any Drive", target_year=2020, target_tmdb_id=5, target_tvdb_id=None, target_imdb_id=None, target_season_number=None),
    dict(target_media_type=None, target_title="Dune Part One", target_year=2021, target_tmdb_id=None, target_tvdb_id=None, target_imdb_id=None, target_season_number=None),
]


def _narrowing(service, target, also=()):
    may = service._may_end_in_target(**{name: value for name, value in target.items() if name not in ("target_media_type", "target_season_number")})
    return lambda per_drive: boxes_merged_with([*per_drive, list(also)], may)[:-1]


@pytest.mark.parametrize("target", TARGETS, ids=lambda t: f"{t['target_title']} {t['target_year']} s{t['target_season_number']}")
def test_a_pass_for_one_title_ends_with_the_groups_a_merge_of_everything_leaves_it(test_db, tmp_path, target):
    folders, service = _drives(tmp_path), AssetRenamerService(test_db)
    everything, _index = get_assets_files(folders)
    wanted, _index = service._filter_assets_for_target(everything, **target)

    related, _index = get_assets_files(folders, narrow=_narrowing(service, target))
    kept, _index = service._filter_assets_for_target(related, **target)
    assert kept == wanted
    assert len(related) < len(everything)


def test_the_office_keeps_its_three_drives_and_leaves_its_namesake_out(test_db, tmp_path):
    folders, service = _drives(tmp_path), AssetRenamerService(test_db)
    related, _index = get_assets_files(folders, narrow=_narrowing(service, TARGETS[0]))
    kept, _index = service._filter_assets_for_target(related, **TARGETS[0])
    files = [os.path.relpath(path, tmp_path) for path in kept[0]["files"]]
    assert len(kept) == 1 and sorted(kept[0]["season_numbers"]) == [1, 2, 3]
    assert {os.path.dirname(path) for path in files} == {"A", "B", "C"} and not any("2001" in path for path in files)
    assert [box["title"] for box in related] == ["The Office", "The Office"]  # the 2005 show of three drives, and its 2001 namesake beside it


def test_a_narrowing_that_keeps_nothing_gives_an_empty_list_and_empty_drives_give_none(tmp_path):
    folders = _drives(tmp_path)
    assert get_assets_files(folders, narrow=lambda per_drive: [[] for _ in per_drive]) == ([], {})
    empty = tmp_path / "empty"
    empty.mkdir()
    assert get_assets_files([str(empty)], narrow=lambda per_drive: per_drive) == (None, None)


def test_the_narrowing_is_handed_every_drives_boxes_in_drive_order(tmp_path):
    folders, seen = _drives(tmp_path), []
    get_assets_files(folders, narrow=lambda per_drive: seen.extend(per_drive) or per_drive)
    assert [len(batch) for batch in seen] == [5, 5, 5]
    assert [os.path.basename(os.path.dirname(batch[0]["files"][0])) for batch in seen] == ["A", "B", "C"]


# ---------------------------------------------------------------- the rename pass itself


def _merged_titles(monkeypatch) -> list:
    """The title of every box a pass hands to the merge."""
    merged, real = [], assets.merge_assets

    def watch(new_assets, *args, **kwargs):
        merged.extend(box["title"] for box in new_assets)
        return real(new_assets, *args, **kwargs)

    monkeypatch.setattr(assets, "merge_assets", watch)
    monkeypatch.setattr("services.asset_renamer.merge_assets", watch)
    return merged


def _pass(test_db, tmp_path, monkeypatch, **more):
    service = AssetRenamerService(test_db)
    monkeypatch.setattr(service, "get_media_from_instances", lambda **kwargs: {"movies": [], "shows": [], "collections": []})
    return service.rename_posters(source_dirs=_drives(tmp_path), destination_dir=str(tmp_path / "dest"), dry_run=True, **more)


def test_a_pass_for_one_title_merges_only_what_may_be_that_title(test_db, tmp_path, monkeypatch):
    merged = _merged_titles(monkeypatch)
    result = _pass(test_db, tmp_path, monkeypatch, target_media_type="movie", target_title="Alien", target_year=1979, target_tmdb_id=348)
    assert sorted(merged) == ["Alien", "Alien"]
    assert result["error"].startswith("No media found")  # past the gather and the narrowing: the pass went on with the title's group


def test_a_full_pass_merges_everything(test_db, tmp_path, monkeypatch):
    merged = _merged_titles(monkeypatch)
    _pass(test_db, tmp_path, monkeypatch)
    assert len(merged) == 15


def test_a_title_on_no_drive_is_reported_as_no_source_for_the_target(test_db, tmp_path, monkeypatch):
    merged = _merged_titles(monkeypatch)
    result = _pass(test_db, tmp_path, monkeypatch, target_media_type="movie", target_title="Not On Any Drive", target_year=2020, target_tmdb_id=5)
    assert result == {"success": False, "error": "No source assets matched webhook target"} and merged == []


def test_empty_drives_are_reported_as_no_assets_for_a_title_too(test_db, tmp_path, monkeypatch):
    empty = tmp_path / "empty"
    empty.mkdir()
    result = AssetRenamerService(test_db).rename_posters(source_dirs=[str(empty)], destination_dir=str(tmp_path / "dest"), dry_run=True,
                                                         target_media_type="movie", target_title="Alien", target_year=1979)
    assert result == {"success": False, "error": "No assets found in the source directories"}


def test_only_the_titles_artwork_is_merged_and_it_reaches_a_title_with_no_poster(test_db, tmp_path, monkeypatch):
    merged = _merged_titles(monkeypatch)
    art = [{**_asset_from_name(name), "type": None, "files": [f"/art/logos/{name}.png"], "slots": build_slots(logo=f"/art/logos/{name}.png")}
           for name in ("Alien (1979) {tmdb-348}", "Dune (2021) {tmdb-438631}", "Arrival (2016) {tmdb-329865}")]
    result = _pass(test_db, tmp_path, monkeypatch, target_media_type="movie", target_title="Alien", target_year=1979, target_tmdb_id=348, artwork_boxes=art)
    assert sorted(merged) == ["Alien", "Alien", "Alien"] and result["error"].startswith("No media found")

    merged.clear()
    result = _pass(test_db, tmp_path / "again", monkeypatch, target_media_type="movie", target_title="Arrival", target_year=2016, target_tmdb_id=329865,
                   artwork_boxes=art)
    assert merged == ["Arrival"] and result["error"].startswith("No media found")
