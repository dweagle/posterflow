"""The request upload picker's rule, asked directly. The routes that show it are tested with the routes."""
import os

from models.setting import Setting
from services import maker_export_picker


def test_export_requested_slots_follow_the_request_type_season_and_notes():
    slots = maker_export_picker._export_requested_slots
    assert slots("movie", None, None) == [None]
    assert slots("collection", None, None) == [None]
    assert slots("person", None, None) == [None]
    assert slots("", None, None) == [None]
    assert slots("show", None, "Seasons: 1") is None
    assert slots("season", 0, None) == [0]
    assert slots("season", None, "Seasons: 3, 1\nplease") == [3, 1]     # the order they were asked in
    assert slots("season", None, "Seasons: x") is None
    assert slots("season", None, "any style") is None


def test_export_slots_keep_a_collection_poster_apart():
    slot, asked = maker_export_picker._export_slot, maker_export_picker._export_slot_requested
    assert slot("Alien (1979) {tmdb-348}") is None
    assert slot("Alien (1979) {tmdb-348} - Collection") == "collection"
    assert slot("Alien (1979) {tmdb-348} - Collection (2)") == "collection"
    assert slot("Dark (2017) {tmdb-1} - Season 3") == 3 and slot("Dark (2017) {tmdb-1} - Specials") == 0
    assert slot("Alien {tmdb-8091} - Collection", "collection") is None   # for a collection request it is the poster
    assert not asked("collection", [None]) and not asked("collection", None)   # a movie request, and a whole show
    assert asked(None, None) and asked(4, None) and asked(2, [2]) and not asked(1, [2])


def _match(stem: str, **request):
    asked = {"tmdb_id": None, "tvdb_id": None, "title": "", "year": None, "seasons": set(), **request}
    return maker_export_picker._export_match(stem, **asked)


def _list(test_db, **request) -> dict:
    asked = {"tmdb_id": None, "tvdb_id": None, "title": "", "year": None, "media_type": "", "season_number": None, "notes": None, **request}
    return maker_export_picker.list_request_exports(test_db, **asked)


def test_export_requested_slots_read_the_first_notes_line_only():
    assert maker_export_picker._export_requested_slots("season", None, "Seasons: 1\n2, 3") == [1]


def test_export_match_of_a_file_without_id_tags_goes_by_title_and_year():
    assert _match("Dark (2017) - Season 3", title="Dark", year=2017, seasons={3}) == "exact"
    assert _match("Dark (2017) - Season 3", title="Dark", year=2017) == "item"
    assert _match("Dark - Season 3", title="Dark", year=2017, seasons={3}) == "exact"   # no year in the name: the title decides
    assert _match("Dark (2016)", title="Dark", year=2017) is None
    assert _match("!!!") is None    # no title on either side is nothing to go by


def test_export_match_by_id_needs_the_same_id_on_both_sides():
    assert _match("Other (2001) {tvdb-5}", tvdb_id=5) == "exact"
    assert _match("Other (2001) {tvdb-5}", tvdb_id=9) is None    # neither side has a TMDB id: that is not a match
    assert _match("Other (2001) {tmdb-7}", tvdb_id=7) is None


def test_export_picker_roots_trim_a_setting_and_skip_a_blank_one(test_db, tmp_path):
    test_db.add(Setting(key="poster_export_folder", value=f"  {tmp_path}  "))
    test_db.add(Setting(key="psd_image_export_folder", value="   "))
    test_db.commit()

    assert maker_export_picker._export_picker_roots(test_db) == [("poster", tmp_path)]


def test_list_request_exports_keeps_the_newest_400_files_and_says_it_cut(test_db, tmp_path):
    test_db.add(Setting(key="poster_export_folder", value=str(tmp_path)))
    test_db.commit()
    for number in range(401):
        path = tmp_path / f"Bulk {number:03d} (2000).jpg"
        path.write_bytes(b"")
        os.utime(path, (1_600_000_000 + number, 1_600_000_000 + number))
    (tmp_path / "a folder.jpg").mkdir()

    listing = _list(test_db)

    names = [f["name"] for f in listing["files"]]
    assert (len(names), listing["truncated"]) == (400, True)
    assert names[0] == "Bulk 400 (2000).jpg" and "Bulk 000 (2000).jpg" not in names


def test_list_request_exports_reads_the_request_type_however_it_is_written(test_db, tmp_path):
    test_db.add(Setting(key="poster_export_folder", value=str(tmp_path)))
    test_db.commit()
    for name in ("Dark (2017) {tmdb-1}.jpg", "Dark (2017) {tmdb-1} - Season 2.jpg"):
        (tmp_path / name).write_bytes(b"")

    listing = _list(test_db, tmdb_id=1, title="Dark", year=2017, media_type=" SHOW ")

    assert sorted(f["name"] for f in listing["files"] if f["selected"]) == ["Dark (2017) {tmdb-1} - Season 2.jpg", "Dark (2017) {tmdb-1}.jpg"]
