import os
from pathlib import Path

from util.posters.scanner import (
    _is_asset_folders,
    artwork_type_of,
    is_artwork_file,
    is_episode_file,
    is_item_alternate,
    is_season_background,
    parse_file_group,
    parse_folder_group,
    process_files,
    scan_files_in_flat_folder,
    scan_files_in_nested_folders,
)


# ---------------------------------------------------------------------------
# _is_asset_folders
# ---------------------------------------------------------------------------


def test_is_asset_folders_true_when_subfolder_present(tmp_path):
    (tmp_path / "MovieFolder").mkdir()
    assert _is_asset_folders(str(tmp_path)) is True


def test_is_asset_folders_false_when_only_files(tmp_path):
    (tmp_path / "poster.jpg").write_bytes(b"img")
    assert _is_asset_folders(str(tmp_path)) is False


def test_is_asset_folders_false_for_nonexistent_path():
    assert _is_asset_folders("/nonexistent/path/xyz") is False


def test_is_asset_folders_skips_hidden_dirs(tmp_path):
    (tmp_path / ".hidden").mkdir()
    assert _is_asset_folders(str(tmp_path)) is False


def test_is_asset_folders_skips_tmp_dir(tmp_path):
    (tmp_path / "tmp").mkdir()
    assert _is_asset_folders(str(tmp_path)) is False


def test_is_asset_folders_false_when_loose_posters_outnumber_folders(tmp_path):
    # A flat drive with one stray folder (a 'duplicates' bin) must stay flat.
    for i in range(3):
        (tmp_path / f"Movie {i} (2010).jpg").write_bytes(b"img")
    (tmp_path / "duplicates").mkdir()
    assert _is_asset_folders(str(tmp_path)) is False


def test_is_asset_folders_true_when_folders_outnumber_loose_posters(tmp_path):
    # A nested drive with one stray loose file stays nested.
    for i in range(3):
        (tmp_path / f"Movie {i} (2010)").mkdir()
    (tmp_path / "stray.jpg").write_bytes(b"img")
    assert _is_asset_folders(str(tmp_path)) is True


def test_is_asset_folders_tie_counts_as_folders(tmp_path):
    (tmp_path / "Movie (2010)").mkdir()
    (tmp_path / "Other (2011).jpg").write_bytes(b"img")
    assert _is_asset_folders(str(tmp_path)) is True


def test_is_asset_folders_ignores_non_image_root_files(tmp_path):
    (tmp_path / "Movie (2010)").mkdir()
    (tmp_path / "readme.txt").write_bytes(b"x")
    (tmp_path / "notes.md").write_bytes(b"x")
    assert _is_asset_folders(str(tmp_path)) is True


# ---------------------------------------------------------------------------
# scan_files_in_flat_folder
# ---------------------------------------------------------------------------


def test_scan_flat_folder_parses_movie(tmp_path):
    (tmp_path / "Inception (2010) {tmdb-27205}.jpg").write_bytes(b"img")
    results = scan_files_in_flat_folder(str(tmp_path))
    assert len(results) == 1
    assert results[0]["type"] == "movies"
    assert results[0]["year"] == 2010
    assert results[0]["tmdb_id"] == 27205


def test_scan_flat_folder_parses_series_with_season_files(tmp_path):
    (tmp_path / "Breaking Bad (2008) {tvdb-81189}.jpg").write_bytes(b"img")
    (tmp_path / "Breaking Bad (2008) {tvdb-81189} - Season 01.jpg").write_bytes(b"img")
    results = scan_files_in_flat_folder(str(tmp_path))
    assert len(results) == 1
    assert results[0]["type"] == "series"


def test_scan_flat_folder_returns_empty_for_missing_dir():
    results = scan_files_in_flat_folder("/no/such/folder")
    assert results == []


def test_scan_flat_folder_skips_hidden_files(tmp_path):
    (tmp_path / ".DS_Store").write_bytes(b"junk")
    (tmp_path / "Inception (2010).jpg").write_bytes(b"img")
    results = scan_files_in_flat_folder(str(tmp_path))
    assert len(results) == 1


def test_scan_flat_folder_groups_multiple_files_for_same_title(tmp_path):
    (tmp_path / "Dune (2021).jpg").write_bytes(b"img")
    (tmp_path / "Dune (2021) - Season 01.jpg").write_bytes(b"img")
    results = scan_files_in_flat_folder(str(tmp_path))
    # Both files belong to the same title → one group
    assert len(results) == 1


# ---------------------------------------------------------------------------
# is_artwork_file / exclude_artwork
# ---------------------------------------------------------------------------


def test_is_artwork_file_nested_names():
    assert is_artwork_file("logo.png")
    assert is_artwork_file("background.jpg")
    assert is_artwork_file("square.jpg")           # Kometa-compatible square art name
    assert not is_artwork_file("squareart.jpg")    # not a name we write or detect
    assert not is_artwork_file("poster.jpg")


def test_is_artwork_file_flat_names():
    assert is_artwork_file("Inception (2010) {tmdb-27205}-logo.png")
    assert is_artwork_file("Inception (2010) {tmdb-27205}-square.jpg")
    assert not is_artwork_file("Inception (2010) {tmdb-27205}.jpg")


def test_artwork_type_of_maps_square_to_squareart():
    """'square' (Kometa name) resolves to the internal 'squareart' type."""
    assert artwork_type_of("square.png") == "squareart"
    assert artwork_type_of("Inception (2010)-square.jpg") == "squareart"
    assert artwork_type_of("logo.png") == "logo"
    assert artwork_type_of("poster.jpg") is None


def test_flat_folder_excludes_artwork_keeps_poster(tmp_path):
    (tmp_path / "Inception (2010) {tmdb-27205}.jpg").write_bytes(b"img")
    (tmp_path / "Inception (2010) {tmdb-27205}-logo.png").write_bytes(b"img")
    (tmp_path / "Inception (2010) {tmdb-27205}-background.jpg").write_bytes(b"img")
    results = scan_files_in_flat_folder(str(tmp_path), exclude_artwork=True)
    assert len(results) == 1
    assert [Path(f).name for f in results[0]["files"]] == ["Inception (2010) {tmdb-27205}.jpg"]


def test_nested_folder_excludes_artwork_keeps_poster(tmp_path):
    movie_dir = tmp_path / "Inception (2010) {tmdb-27205}"
    movie_dir.mkdir()
    (movie_dir / "poster.jpg").write_bytes(b"img")
    (movie_dir / "logo.png").write_bytes(b"img")
    (movie_dir / "background.jpg").write_bytes(b"img")
    results = scan_files_in_nested_folders(str(tmp_path), exclude_artwork=True)
    assert len(results) == 1
    assert [Path(f).name for f in results[0]["files"]] == ["poster.jpg"]


def test_nested_folder_artwork_only_is_dropped_when_excluded(tmp_path):
    # A folder with only artwork (no poster) must not read as "has a poster".
    movie_dir = tmp_path / "Inception (2010) {tmdb-27205}"
    movie_dir.mkdir()
    (movie_dir / "logo.png").write_bytes(b"img")
    (movie_dir / "background.jpg").write_bytes(b"img")
    results = scan_files_in_nested_folders(str(tmp_path), exclude_artwork=True)
    assert results == []


def test_cleanup_default_sees_artwork_only_folder(tmp_path):
    # Default (exclude_artwork=False) must still scan an artwork-only folder as one asset
    # so cleanup can remove the whole folder (folder-level rmtree) when media is orphaned.
    movie_dir = tmp_path / "Inception (2010) {tmdb-27205}"
    movie_dir.mkdir()
    (movie_dir / "logo.png").write_bytes(b"img")
    (movie_dir / "background.jpg").write_bytes(b"img")
    results = scan_files_in_nested_folders(str(tmp_path))
    assert len(results) == 1
    # The representative file lives inside the item folder → cleanup rmtrees the folder.
    assert Path(results[0]["files"][0]).parent == movie_dir


# ---------------------------------------------------------------------------
# scan_files_in_nested_folders
# ---------------------------------------------------------------------------


def test_scan_nested_folders_parses_movie_folder(tmp_path):
    movie_dir = tmp_path / "Inception (2010) {tmdb-27205}"
    movie_dir.mkdir()
    (movie_dir / "poster.jpg").write_bytes(b"img")
    results = scan_files_in_nested_folders(str(tmp_path))
    assert len(results) == 1
    assert results[0]["type"] == "movies"
    assert results[0]["tmdb_id"] == 27205


def test_scan_nested_folders_skips_empty_subfolders(tmp_path):
    (tmp_path / "EmptyFolder").mkdir()
    results = scan_files_in_nested_folders(str(tmp_path))
    assert results == []


def test_scan_nested_folders_skips_hidden_dirs(tmp_path):
    hidden = tmp_path / ".hidden"
    hidden.mkdir()
    (hidden / "poster.jpg").write_bytes(b"img")
    results = scan_files_in_nested_folders(str(tmp_path))
    assert results == []


def test_scan_nested_folders_skips_non_image_files(tmp_path):
    folder = tmp_path / "Movie (2020)"
    folder.mkdir()
    (folder / "readme.txt").write_bytes(b"text")
    results = scan_files_in_nested_folders(str(tmp_path))
    # txt file is not an image → folder is skipped as empty
    assert results == []


# ---------------------------------------------------------------------------
# parse_folder_group
# ---------------------------------------------------------------------------


def test_parse_folder_group_movie(tmp_path):
    folder = tmp_path / "Inception (2010) {tmdb-27205}"
    folder.mkdir()
    files = ["poster.jpg"]
    (folder / "poster.jpg").write_bytes(b"img")
    result = parse_folder_group(str(folder), "Inception (2010) {tmdb-27205}", files)
    assert result["type"] == "movies"
    assert result["year"] == 2010
    assert result["tmdb_id"] == 27205


def test_parse_folder_group_series_detected_by_multiple_season_files(tmp_path):
    folder = tmp_path / "Breaking Bad (2008)"
    folder.mkdir()
    files = ["Season 01.jpg", "Season 02.jpg"]
    for f in files:
        (folder / f).write_bytes(b"img")
    result = parse_folder_group(str(folder), "Breaking Bad (2008)", files)
    assert result["type"] == "series"


def test_parse_folder_group_collection_when_no_year(tmp_path):
    folder = tmp_path / "Avengers Collection"
    folder.mkdir()
    (folder / "poster.jpg").write_bytes(b"img")
    result = parse_folder_group(str(folder), "Avengers Collection", ["poster.jpg"])
    assert result["type"] == "collections"
    assert result["year"] is None


# ---------------------------------------------------------------------------
# parse_file_group
# ---------------------------------------------------------------------------


def test_parse_file_group_movie(tmp_path):
    (tmp_path / "Inception (2010) {tmdb-27205}.jpg").write_bytes(b"img")
    result = parse_file_group(
        str(tmp_path),
        "Inception (2010) {tmdb-27205}",
        ["Inception (2010) {tmdb-27205}.jpg"],
    )
    assert result["type"] == "movies"
    assert result["year"] == 2010


def test_parse_file_group_series_by_season_file(tmp_path):
    (tmp_path / "Show (2020) - Season 01.jpg").write_bytes(b"img")
    result = parse_file_group(
        str(tmp_path),
        "Show (2020)",
        ["Show (2020) - Season 01.jpg"],
    )
    assert result["type"] == "series"


def test_parse_file_group_collection_no_year(tmp_path):
    (tmp_path / "Marvel Collection.jpg").write_bytes(b"img")
    result = parse_file_group(
        str(tmp_path),
        "Marvel Collection",
        ["Marvel Collection.jpg"],
    )
    assert result["type"] == "collections"


# ---------------------------------------------------------------------------
# process_files (integration: chooses flat vs nested automatically)
# ---------------------------------------------------------------------------


def test_scan_flat_folder_ignores_subfolders(tmp_path):
    (tmp_path / "127 Hours (2010) {tmdb-44115}.jpg").write_bytes(b"img")
    (tmp_path / "duplicates").mkdir()
    (tmp_path / "duplicates" / "127 Hours (2010) {tmdb-44115}.jpg").write_bytes(b"img")
    results = scan_files_in_flat_folder(str(tmp_path))
    assert [r["title"] for r in results] == ["127 Hours"]
    assert results[0]["files"] == [str(tmp_path / "127 Hours (2010) {tmdb-44115}.jpg")]


def test_process_files_mixed_root_keeps_loose_posters(tmp_path):
    # LionCityGaming layout: hundreds of loose posters beside one 'duplicates' folder.
    for i in range(5):
        (tmp_path / f"Movie {i} (201{i}) {{tmdb-{100 + i}}}.jpg").write_bytes(b"img")
    (tmp_path / "duplicates").mkdir()
    (tmp_path / "duplicates" / "Movie 0 (2010) {tmdb-100}.jpg").write_bytes(b"img")
    results = process_files(str(tmp_path))
    assert sorted(r["title"] for r in results) == [f"Movie {i}" for i in range(5)]
    assert all(os.path.dirname(f) == str(tmp_path) for r in results for f in r["files"])


def test_process_files_flat_folder(tmp_path):
    (tmp_path / "Inception (2010).jpg").write_bytes(b"img")
    results = process_files(str(tmp_path))
    assert results is not None
    assert len(results) >= 1


def test_process_files_nested_folder(tmp_path):
    movie_dir = tmp_path / "Inception (2010) {tmdb-27205}"
    movie_dir.mkdir()
    (movie_dir / "poster.jpg").write_bytes(b"img")
    results = process_files(str(tmp_path))
    assert results is not None
    assert len(results) == 1


def test_process_files_returns_none_for_empty_folder(tmp_path):
    results = process_files(str(tmp_path))
    assert results is None


# ---------------------------------------------------------------------------
# id parsing (the scanner reports ids as-found; no-match diagnosis lives in match.py)
# ---------------------------------------------------------------------------


def test_series_imdb_only_parsed_as_found(tmp_path):
    # An imdb-only series folder is legitimate when the library item also carries an imdb
    # (e.g. Sonarr folders named "{imdb-...}"), so the scanner reports it without judging
    # matchability — that call needs the media side and lives in match.py.
    folder = tmp_path / "RIPLEY (2024) {imdb-tt11016042}"
    folder.mkdir()
    (folder / "poster.jpg").write_bytes(b"x")
    (folder / "Season01.jpg").write_bytes(b"x")

    results = scan_files_in_nested_folders(str(tmp_path))

    assert len(results) == 1
    assert results[0]["type"] == "series"
    assert results[0]["imdb_id"] == "tt11016042"
    assert results[0]["tvdb_id"] is None


def test_series_all_ids_parsed(tmp_path):
    folder = tmp_path / "RIPLEY (2024) {tmdb-94028} {tvdb-372727} {imdb-tt11016042}"
    folder.mkdir()
    (folder / "poster.jpg").write_bytes(b"x")

    results = scan_files_in_nested_folders(str(tmp_path))

    assert (results[0]["tmdb_id"], results[0]["tvdb_id"], results[0]["imdb_id"]) == (
        94028, 372727, "tt11016042",
    )


# ---------------------------------------------------------------------------
# episode cards and season backgrounds
# ---------------------------------------------------------------------------


def test_is_episode_file_names():
    for name in ("S01E01.jpg", "s1e2.png", "S01E100.jpg", "S01E01_background.jpg", "S01E01-fanart.jpg",
                 "Show (2020) {tvdb-1}_S01E01.jpg", "Show (2020)_S01E01_background.png"):
        assert is_episode_file(name), name
    for name in ("poster.jpg", "Season01.jpg", "Show (2020)_Season01.jpg", "Show (2020).jpg", "background.jpg",
                 "MS08E01 (1996).jpg", "Class of S01E01.jpg"):
        assert not is_episode_file(name), name


def test_is_season_background_names():
    for name in ("Season01_background.jpg", "season1-background.png", "Season01-art.jpg", "Season01-backdrop.jpg",
                 "Season00-fanart.jpg", "Show (2020) {tvdb-1}_Season01_background.jpg", "Show (2020)_Season01-fanart.png"):
        assert is_season_background(name), name
    for name in ("Season01.jpg", "Show (2020)_Season01.jpg", "Show (2020) - Season 1.jpg", "background.jpg",
                 "Show (2020)-background.jpg", "Season01_alt.jpg", "poster.jpg"):
        assert not is_season_background(name), name


def test_artwork_type_of_leaves_season_and_episode_backgrounds_alone():
    for name in ("Season01-background.jpg", "S01E01-background.jpg", "Show (2020)_Season01-background.jpg",
                 "Show (2020)_S01E01-background.jpg"):
        assert artwork_type_of(name) is None, name
    assert artwork_type_of("background.jpg") == "background"
    assert artwork_type_of("Show (2020)-background.jpg") == "background"


def test_nested_folder_never_takes_an_episode_card_as_the_poster(tmp_path):
    show_dir = tmp_path / "Andor (2022) {tvdb-393189}"
    show_dir.mkdir()
    for name in ("Season01.jpg", "S01E01.jpg", "S01E02.jpg", "S01E01-background.jpg",
                 "Season01_background.png", "Season01-background.jpg", "Season01-fanart.jpg"):
        (show_dir / name).write_bytes(b"img")
    cards_only = tmp_path / "Severance (2022) {tvdb-371980}"
    cards_only.mkdir()
    (cards_only / "S01E01.jpg").write_bytes(b"img")
    artwork = {"logo": [], "background": [], "squareart": []}

    results = scan_files_in_nested_folders(str(tmp_path), artwork_out=artwork)

    assert len(results) == 1
    assert [Path(f).name for f in results[0]["files"]] == ["Season01.jpg"]
    assert results[0]["slots"]["poster"] is None
    assert Path(results[0]["slots"]["seasons"][1]).name == "Season01.jpg"
    assert artwork["background"] == []


def test_flat_folder_skips_episode_cards(tmp_path):
    for name in ("Andor (2022).jpg", "Andor (2022)_Season01.jpg", "Andor (2022)_S01E01.jpg", "Andor (2022)_S01E01-background.jpg",
                 "Andor (2022)_Season01_background.png", "Andor (2022)_Season01-background.jpg"):
        (tmp_path / name).write_bytes(b"img")
    artwork = {"logo": [], "background": [], "squareart": []}

    results = scan_files_in_flat_folder(str(tmp_path), artwork_out=artwork)

    assert len(results) == 1
    assert sorted(Path(f).name for f in results[0]["files"]) == ["Andor (2022).jpg", "Andor (2022)_Season01.jpg"]
    assert artwork["background"] == []


def test_is_item_alternate_names():
    for name in ("art.jpg", "Backdrop.png", "fanart.jpg", "clearlogo.png", "square_art.jpg", "squareArt.jpg", "backgroundSquare.jpg"):
        assert is_item_alternate(name, "Andor (2022)"), name
        assert not is_item_alternate(name), name
    for name in ("Andor (2022)_background.jpg", "Andor (2022) {tvdb-1}_background.jpg", "Andor (2022)-fanart.jpg", "Andor {tvdb-1}-art.jpg",
                 "Andor (2022)-backdrop.jpg", "Andor (2022)_logo.png", "Andor (2022)-clearlogo.png", "Andor (2022)_square.jpg",
                 "Andor (2022)_square_art.jpg", "Andor (2022)-squareArt.jpg", "Andor (2022)-backgroundSquare.jpg"):
        assert is_item_alternate(name), name
    for name in ("poster.jpg", "cover.jpg", "folder.jpg", "background.jpg", "logo.png", "square.jpg", "Season01.jpg"):
        assert not is_item_alternate(name, "Andor (2022)"), name
    for name in ("Andor (2022).jpg", "Pop-Art.jpg", "Marvel Cinematic Universe_background.jpg", "Andor (2022)-background.jpg",
                 "Andor (2022)-logo.png", "Andor (2022)-square.jpg", "Andor (2022)_Season01.jpg"):
        assert not is_item_alternate(name), name
    assert not is_item_alternate("Art.jpg", "Art")


def test_nested_folder_never_takes_art_under_another_name_as_the_poster(tmp_path):
    show_dir = tmp_path / "Andor (2022) {tvdb-393189}"
    show_dir.mkdir()
    for name in ("Season01.jpg", "fanart.jpg", "backdrop.jpg", "clearlogo.png", "squareArt.jpg"):
        (show_dir / name).write_bytes(b"img")
    only_art = tmp_path / "Severance (2022) {tvdb-371980}"
    only_art.mkdir()
    (only_art / "fanart.jpg").write_bytes(b"img")
    named_after_folder = tmp_path / "Art"
    named_after_folder.mkdir()
    (named_after_folder / "Art.jpg").write_bytes(b"img")

    results = {r["title"]: r for r in scan_files_in_nested_folders(str(tmp_path))}

    assert set(results) == {"Andor", "Art"}
    assert [Path(f).name for f in results["Andor"]["files"]] == ["Season01.jpg"]
    assert results["Andor"]["slots"]["poster"] is None
    assert [Path(f).name for f in results["Art"]["files"]] == ["Art.jpg"]


def test_flat_folder_skips_art_under_another_name(tmp_path):
    for name in ("Andor (2022).jpg", "Andor (2022)_background.jpg", "Andor (2022)-fanart.jpg", "Andor (2022)_logo.png", "Pop-Art.jpg"):
        (tmp_path / name).write_bytes(b"img")

    results = scan_files_in_flat_folder(str(tmp_path))

    assert sorted(Path(f).name for r in results for f in r["files"]) == ["Andor (2022).jpg", "Pop-Art.jpg"]
