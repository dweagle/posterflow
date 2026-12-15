import json
import os

import pytest

from models.setting import Setting, get_setting
from services.asset_renamer import AssetRenamerService


# ---------------------------------------------------------------------------
# Placement characterization — pins the EXACT current rename_files output so the
# upcoming "walk slots" migration can be proven byte-identical. Behavior probed,
# not assumed (incl. the no-space "Season01" skip and first-source-wins dedup).
# ---------------------------------------------------------------------------


def _seed(src, names):
    src.mkdir(parents=True, exist_ok=True)
    for n in names:
        (src / n).write_bytes(b"x")
    return {n: str(src / n) for n in names}


def _matched(movies=None, series=None, collections=None):
    return {"collections": collections or [], "movies": movies or [], "shows": series or []}


def test_placement_movie_nested_and_flat(test_db, tmp_path):
    f = _seed(tmp_path / "src", ["Inception (2010).jpg"])
    m = _matched(movies=[{"title": "Inception", "year": 2010, "folder": "Inception (2010)", "files": [f["Inception (2010).jpg"]]}])
    svc = AssetRenamerService(test_db)

    nested = tmp_path / "nested"; nested.mkdir()
    svc.rename_files(m, str(nested), action_type="copy", asset_folders=True, dry_run=False)
    assert (nested / "Inception (2010)" / "poster.jpg").is_file()

    flat = tmp_path / "flat"; flat.mkdir()
    svc.rename_files(m, str(flat), action_type="copy", asset_folders=False, dry_run=False)
    assert (flat / "Inception (2010).jpg").is_file()


def test_placement_series_seasons_and_specials(test_db, tmp_path):
    f = _seed(tmp_path / "src", [
        "Show - Season 01.jpg",   # -> Season01.jpg
        "Show - Season01.jpg",    # no space -> SKIPPED (number regex needs the space)
        "Show - Specials.jpg",    # -> Season00.jpg
        "Show.jpg",               # -> poster.jpg
    ])
    files = [f["Show - Season 01.jpg"], f["Show - Season01.jpg"], f["Show - Specials.jpg"], f["Show.jpg"]]
    m = _matched(series=[{"title": "Show", "year": 2020, "folder": "Show (2020)", "files": files}])
    svc = AssetRenamerService(test_db)

    nested = tmp_path / "nested"; nested.mkdir()
    svc.rename_files(m, str(nested), action_type="copy", asset_folders=True, dry_run=False)
    item = nested / "Show (2020)"
    assert sorted(p.name for p in item.iterdir()) == ["Season00.jpg", "Season01.jpg", "poster.jpg"]

    flat = tmp_path / "flat"; flat.mkdir()
    svc.rename_files(m, str(flat), action_type="copy", asset_folders=False, dry_run=False)
    assert sorted(os.listdir(flat)) == ["Show (2020).jpg", "Show (2020)_Season00.jpg", "Show (2020)_Season01.jpg"]


def test_placement_collection_nested(test_db, tmp_path):
    f = _seed(tmp_path / "src", ["Marvel Collection.jpg"])
    m = _matched(collections=[{"title": "Marvel Collection", "year": None, "folder": "Marvel Collection", "files": [f["Marvel Collection.jpg"]]}])
    svc = AssetRenamerService(test_db)
    dest = tmp_path / "dest"; dest.mkdir()
    svc.rename_files(m, str(dest), action_type="copy", asset_folders=True, dry_run=False)
    assert (dest / "Marvel Collection" / "poster.jpg").is_file()


def test_placement_first_source_wins_on_dest_collision(test_db, tmp_path):
    # Two non-season files for one item both target poster.jpg; the FIRST wins, second skipped.
    f = _seed(tmp_path / "src", ["Show first.jpg", "Show second.jpg"])
    (tmp_path / "src" / "Show first.jpg").write_bytes(b"AAA")
    (tmp_path / "src" / "Show second.jpg").write_bytes(b"BBB")
    m = _matched(movies=[{"title": "Show", "year": 2020, "folder": "Show (2020)",
                          "files": [f["Show first.jpg"], f["Show second.jpg"]]}])
    svc = AssetRenamerService(test_db)
    dest = tmp_path / "dest"; dest.mkdir()
    svc.rename_files(m, str(dest), action_type="copy", asset_folders=True, dry_run=False)
    assert (dest / "Show (2020)" / "poster.jpg").read_bytes() == b"AAA"


def test_placement_places_artwork_alongside_poster(test_db, tmp_path):
    # The unified proof: one rename_files call places the poster AND the item's logo/background/
    # square through the same loop — they are slots on ONE matched box, not a second lookup.
    from util.data.construct import build_slots
    from util.data.normalization import normalize_titles

    src = tmp_path / "src"; _seed(src, ["Inception (2010).jpg"])
    art = tmp_path / "art"; _seed(art, ["logo.png", "background.jpg", "square.jpg"])
    poster = str(src / "Inception (2010).jpg")
    box = {
        "title": "Inception", "year": 2010, "tmdb_id": 27205, "tvdb_id": None, "imdb_id": None,
        "normalized_title": normalize_titles("Inception"), "type": "movies",
        "slots": build_slots(poster=poster, logo=str(art / "logo.png"),
                             background=str(art / "background.jpg"), square=str(art / "square.jpg")),
    }
    m = _matched(movies=[{"title": "Inception", "year": 2010, "tmdb_id": 27205,
                          "folder": "Inception (2010)", "files": [poster], "asset_ref": box}])
    svc = AssetRenamerService(test_db)
    dest = tmp_path / "dest"; dest.mkdir()
    svc.rename_files(m, str(dest), action_type="copy", asset_folders=True, dry_run=False)

    item = dest / "Inception (2010)"
    assert sorted(p.name for p in item.iterdir()) == ["background.jpg", "logo.png", "poster.jpg", "square.jpg"]


def test_placement_places_artwork_without_a_poster(test_db, tmp_path):
    # "Place artwork anyway": an item with artwork but NO poster still gets its logo/square.
    # Now it needs no special case — an artwork-only box simply matches as itself.
    from util.data.construct import build_slots
    from util.data.normalization import normalize_titles

    art = tmp_path / "art"; _seed(art, ["logo.png", "square.jpg"])
    files = [str(art / "logo.png"), str(art / "square.jpg")]
    box = {
        "title": "Loki", "year": 2021, "tmdb_id": None, "tvdb_id": 84958, "imdb_id": None,
        "normalized_title": normalize_titles("Loki"), "type": None,
        "slots": build_slots(logo=str(art / "logo.png"), square=str(art / "square.jpg")),
        "files": files,
    }
    matched = _matched(series=[{"title": "Loki", "year": 2021, "tvdb_id": 84958,
                                "folder": "Loki (2021)", "files": files, "asset_ref": box}])
    svc = AssetRenamerService(test_db)
    dest = tmp_path / "dest"; dest.mkdir()
    svc.rename_files(matched, str(dest), action_type="copy", asset_folders=True, dry_run=False)

    item = dest / "Loki (2021)"
    assert sorted(p.name for p in item.iterdir()) == ["logo.png", "square.jpg"]


def test_rename_posters_places_poster_and_artwork_and_counts(test_db, tmp_path, monkeypatch):
    # End-to-end poster pass: one rename_posters run places the poster AND the item's artwork
    # off a single matched box, and reports the artwork tally in stats.
    from util.data.construct import build_slots
    from util.data.normalization import normalize_titles

    posrc = tmp_path / "Movie One.jpg"; posrc.write_bytes(b"p")
    art = tmp_path / "art"; _seed(art, ["logo.png", "square.jpg"])
    box = {"title": "Movie One", "year": 2024, "tmdb_id": 123, "tvdb_id": None, "imdb_id": None,
           "normalized_title": normalize_titles("Movie One"), "type": "movies",
           "files": [str(posrc)],
           "slots": build_slots(poster=str(posrc), logo=str(art / "logo.png"), square=str(art / "square.jpg"))}
    matched = {
        "collections": [], "shows": [],
        "movies": [{"title": "Movie One", "year": 2024, "tmdb_id": 123,
                    "folder": "Movie One (2024)", "files": [str(posrc)], "asset_ref": box}],
    }
    media = {"movies": [{"title": "Movie One", "year": 2024, "tmdb_id": 123, "folder": "Movie One (2024)"}],
             "shows": [], "collections": []}

    service = AssetRenamerService(test_db)
    monkeypatch.setattr("services.asset_renamer.get_assets_files", lambda source_dirs, per_dir_callback=None: ([{"title": "Movie One", "files": [str(posrc)]}], {"m": []}))
    monkeypatch.setattr("services.asset_renamer.match_assets_to_media", lambda *a, **k: matched)

    dest = tmp_path / "dest"; dest.mkdir()
    result = service.rename_posters(source_dirs=["/x"], destination_dir=str(dest), asset_folders=True,
                                    dry_run=False, media_dict=media, artwork_boxes=[box])

    item = dest / "Movie One (2024)"
    assert (item / "poster.jpg").is_file()
    assert (item / "logo.png").is_file()
    assert (item / "square.jpg").is_file()
    assert result["success"] is True
    assert result["stats"]["artwork"] == 2
    # Artwork stays OUT of poster-only stats: one poster matched, and style counts (which feed
    # community-list reconcile) tally only the poster, not the 2 artwork files.
    assert result["stats"]["total_matched"] == 1
    assert sum(result["stats"]["style_counts"].values()) == 1


def test_style_counts_attribute_by_drive_folder_not_index(test_db, tmp_path, monkeypatch):
    """Style attribution comes from which drive folder the winning file sits under — it must
    work with ZERO rows in the poster index. (The old index join binned a whole drive's
    winners as 'Unknown' whenever its rows were missing/stale, and Unknown never renders in
    the style lists, so still-subscribed drives' items vanished from the report.)"""
    from models.drive import Drive
    from util.data.normalization import normalize_titles

    mm_root = tmp_path / "mm"; cl_root = tmp_path / "cl"
    mm = _seed(mm_root, ["Movie One (2024).jpg"])
    cl = _seed(cl_root, ["Movie Two (2023).jpg"])
    test_db.add_all([
        Drive(name="MM Drive", drive_id="mm-1", style_type="MM2K", subscribed=True, custom_path=str(mm_root)),
        Drive(name="CL Drive", drive_id="cl-1", style_type="CL2K", subscribed=True, custom_path=str(cl_root)),
    ])
    test_db.commit()
    # Deliberately NO Poster index rows.

    def _box(title, year, tmdb_id, path):
        return {"title": title, "year": year, "tmdb_id": tmdb_id, "tvdb_id": None, "imdb_id": None,
                "normalized_title": normalize_titles(title), "type": "movies", "files": [path]}

    matched = _matched(movies=[
        {"title": "Movie One", "year": 2024, "tmdb_id": 1, "folder": "Movie One (2024)",
         "files": [mm["Movie One (2024).jpg"]], "asset_ref": _box("Movie One", 2024, 1, mm["Movie One (2024).jpg"])},
        {"title": "Movie Two", "year": 2023, "tmdb_id": 2, "folder": "Movie Two (2023)",
         "files": [cl["Movie Two (2023).jpg"]], "asset_ref": _box("Movie Two", 2023, 2, cl["Movie Two (2023).jpg"])},
    ])
    media = {"movies": [{"title": "Movie One", "year": 2024, "tmdb_id": 1, "folder": "Movie One (2024)"},
                        {"title": "Movie Two", "year": 2023, "tmdb_id": 2, "folder": "Movie Two (2023)"}],
             "shows": [], "collections": []}

    monkeypatch.setattr(
        "services.asset_renamer.get_assets_files",
        lambda source_dirs, per_dir_callback=None: (
            [{"title": "Movie One", "files": [mm["Movie One (2024).jpg"]]},
             {"title": "Movie Two", "files": [cl["Movie Two (2023).jpg"]]}],
            {"m": []},
        ),
    )
    monkeypatch.setattr("services.asset_renamer.match_assets_to_media", lambda *a, **k: matched)

    dest = tmp_path / "dest"; dest.mkdir()
    result = AssetRenamerService(test_db).rename_posters(
        source_dirs=[str(mm_root), str(cl_root)], destination_dir=str(dest),
        asset_folders=True, dry_run=False, media_dict=media,
    )

    assert result["success"] is True
    assert result["stats"]["style_counts"] == {"MM2K": 1, "CL2K": 1}
    fallback_titles = {item["title"] for item in result["stats"]["style_fallbacks"]["MM2K"]}
    assert fallback_titles == {"Movie One"}
    usage = {u["drive_id"]: u for u in result["stats"]["drive_usage"]}
    assert usage["mm-1"]["count"] == 1 and usage["mm-1"]["name"] == "MM Drive" and usage["mm-1"]["style"] == "MM2K"
    assert usage["cl-1"]["count"] == 1 and usage["cl-1"]["style"] == "CL2K"
    assert result["stats"]["style_fallbacks"]["MM2K"][0]["drive_id"] == "mm-1"


def test_merge_slots_records_poster_and_season_runners():
    """Slot losers land in the box's slot_runners (poster + seasons only), winners in slots."""
    from util.posters.assets import merge_slots

    prio = {"/drives/A": 0, "/drives/B": 1}
    final = {"slots": {"poster": "/drives/B/x/Movie.jpg", "seasons": {1: "/drives/B/x/S1.jpg"}}}
    new = {"slots": {"poster": "/drives/A/x/Movie.jpg", "seasons": {1: "/drives/A/x/S1.jpg", 2: "/drives/A/x/S2.jpg"}}}
    merge_slots(final, new, prio)  # incoming outranks current

    assert final["slots"]["poster"] == "/drives/A/x/Movie.jpg"
    assert final["slots"]["seasons"] == {1: "/drives/A/x/S1.jpg", 2: "/drives/A/x/S2.jpg"}
    assert final["slot_runners"]["poster"] == ["/drives/B/x/Movie.jpg"]
    assert final["slot_runners"]["seasons"] == {1: ["/drives/B/x/S1.jpg"]}

    # current outranks incoming -> the incoming file is the runner
    merge_slots(final, {"slots": {"poster": "/drives/B/y/Movie.jpg", "seasons": {}}}, prio)
    assert final["slots"]["poster"] == "/drives/A/x/Movie.jpg"
    assert final["slot_runners"]["poster"] == ["/drives/B/x/Movie.jpg", "/drives/B/y/Movie.jpg"]


def test_merge_slots_records_artwork_slot_runners():
    """Artwork slot losers are recorded too — they feed the artwork drive-usage report."""
    from util.posters.assets import merge_slots

    prio = {"/drives/A": 0, "/drives/B": 1}
    final = {"slots": {"poster": None, "logo": "/drives/B/x/logos/T.png", "seasons": {}}}
    new = {"slots": {"poster": None, "logo": "/drives/A/x/logos/T.png",
                     "background": "/drives/A/x/backgrounds/T.jpg", "seasons": {}}}
    merge_slots(final, new, prio)

    assert final["slots"]["logo"] == "/drives/A/x/logos/T.png"
    assert final["slots"]["background"] == "/drives/A/x/backgrounds/T.jpg"
    assert final["slot_runners"]["logo"] == ["/drives/B/x/logos/T.png"]
    assert "background" not in final["slot_runners"]  # no competition -> no runner


def test_build_artwork_drive_usage(test_db, tmp_path):
    """Artwork winners/losers aggregate per artwork drive, with slot-tagged item lists."""
    from models.artwork_drive import ArtworkDrive
    from services.asset_renamer import build_artwork_drive_usage

    a_root = tmp_path / "art-a"; b_root = tmp_path / "art-b"
    a_root.mkdir(); b_root.mkdir()
    test_db.add_all([
        ArtworkDrive(name="Art A", drive_id="art-a", subscribed=True, custom_path=str(a_root)),
        ArtworkDrive(name="Art B", drive_id="art-b", subscribed=True, custom_path=str(b_root)),
    ])
    test_db.commit()

    win_logo = str(a_root / "Item" / "logos" / "Movie One (2024).png")
    lost_logo = str(b_root / "Item" / "logos" / "Movie One (2024).png")
    win_bg = str(b_root / "Item" / "backgrounds" / "Movie One (2024).jpg")
    artwork_renamed = {
        "winning_files": {
            "/dest/Movie One (2024)/logo.png": (win_logo, "Movie One", 2024, "movie", "logo", 1, None, None, None, None),
            "/dest/Movie One (2024)/background.jpg": (win_bg, "Movie One", 2024, "movie", "background", 1, None, None, None, None),
        },
        "outranked_files": [("/dest/Movie One (2024)/logo.png", lost_logo)],
    }

    result = build_artwork_drive_usage(test_db, artwork_renamed)
    usage = {u["drive_id"]: u for u in result["artwork_drive_usage"]}
    assert usage["art-a"]["count"] == 1 and usage["art-a"]["outranked"] == 0
    assert usage["art-b"]["count"] == 1 and usage["art-b"]["outranked"] == 1
    assert [i["slot"] for i in result["artwork_drive_items"]["art-a"]] == ["logo"]
    assert [i["slot"] for i in result["artwork_drive_items"]["art-b"]] == ["background"]
    assert [(i["title"], i["slot"]) for i in result["artwork_drive_outranked"]["art-b"]] == [("Movie One", "logo")]
    assert result["artwork_drive_items"]["art-a"][0]["file"] == win_logo
    assert result["artwork_drive_outranked"]["art-b"][0]["file"] == lost_logo


def _override_fixture(test_db, tmp_path):
    from models.drive import Drive

    mm_root = tmp_path / "mm"; cl_root = tmp_path / "cl"
    mm_root.mkdir(); cl_root.mkdir()
    test_db.add_all([
        Drive(name="MM Drive", drive_id="mm-1", style_type="MM2K", subscribed=True, custom_path=str(mm_root)),
        Drive(name="CL Drive", drive_id="cl-1", style_type="CL2K", subscribed=True, custom_path=str(cl_root)),
    ])
    test_db.commit()
    mm = lambda n: str(mm_root / n)  # noqa: E731
    cl = lambda n: str(cl_root / n)  # noqa: E731
    box = {
        "slots": {"poster": mm("Show One (2020).jpg"), "seasons": {1: mm("S1.jpg"), 2: mm("S2.jpg")}},
        "slot_runners": {"poster": [cl("Show One (2020).jpg")], "seasons": {1: [cl("S1.jpg")]}},  # no CL Season 2
    }
    matched = {"collections": [], "movies": [], "shows": [{
        "title": "Show One", "year": 2020, "tmdb_id": 77, "folder": "Show One (2020)",
        "files": [box["slots"]["poster"]], "asset_ref": box,
    }]}
    return box, matched, mm, cl


def test_apply_poster_overrides_single_season(test_db, tmp_path):
    """A season-level pick flips only that season; the displaced winner becomes a runner."""
    from models.poster_override import PosterOverride
    from services.asset_renamer import apply_poster_overrides

    box, matched, mm, cl = _override_fixture(test_db, tmp_path)
    test_db.add(PosterOverride(media_type="show", tmdb_id=77, title="Show One", year=2020,
                               scope="slot", season=1, drive_id="cl-1"))
    test_db.commit()

    assert apply_poster_overrides(test_db, matched) == 1
    assert box["slots"]["poster"] == mm("Show One (2020).jpg")
    assert box["slots"]["seasons"][1] == cl("S1.jpg")
    assert box["slot_runners"]["seasons"][1] == [mm("S1.jpg")]


def test_apply_poster_overrides_whole_set_skips_missing_candidates(test_db, tmp_path):
    """Set scope flips every slot the drive offers; slots it lacks stay on normal priority.
    Title+year matching works when the override has no tmdb id."""
    from models.poster_override import PosterOverride
    from services.asset_renamer import apply_poster_overrides

    box, matched, mm, cl = _override_fixture(test_db, tmp_path)
    test_db.add(PosterOverride(media_type="show", tmdb_id=None, title="show one", year=2020,
                               scope="set", season=None, drive_id="cl-1"))
    test_db.commit()

    assert apply_poster_overrides(test_db, matched) == 2  # poster + season 1
    assert box["slots"]["poster"] == cl("Show One (2020).jpg")
    assert box["slots"]["seasons"][1] == cl("S1.jpg")
    assert box["slots"]["seasons"][2] == mm("S2.jpg")  # CL has no Season 2 -> unchanged
    assert box["slot_runners"]["poster"] == [mm("Show One (2020).jpg")]


def test_apply_poster_overrides_prunes_redundant_pin(test_db, tmp_path):
    """An override pinning the drive that already wins by priority does nothing and is
    auto-removed; one that can't find a candidate (drive missing the file) is kept."""
    from models.poster_override import PosterOverride
    from services.asset_renamer import apply_poster_overrides

    box, matched, mm, cl = _override_fixture(test_db, tmp_path)
    test_db.add(PosterOverride(media_type="show", tmdb_id=77, title="Show One", year=2020,
                               scope="slot", season=None, drive_id="mm-1"))  # mm already wins
    test_db.add(PosterOverride(media_type="show", tmdb_id=77, title="Show One", year=2020,
                               scope="slot", season=2, drive_id="cl-1"))  # cl has no Season 2
    test_db.commit()

    assert apply_poster_overrides(test_db, matched) == 0
    remaining = test_db.query(PosterOverride).all()
    assert [(o.scope, o.season, o.drive_id) for o in remaining] == [("slot", 2, "cl-1")]
    assert box["slots"]["poster"] == mm("Show One (2020).jpg")


def test_merge_assets_tmdb_year_guard_blocks_cross_namespace_fuse(tmp_path):
    """A movie and a show can share one tmdb number (separate namespaces). With the guard,
    a tmdb-only id match with disagreeing years stays two boxes; agreeing years still merge."""
    from util.posters.assets import merge_assets
    from util.posters.index import create_new_empty_index
    from util.data.normalization import normalize_titles

    def art_box(title, year, tmdb_id, drive, tvdb_id=None):
        logo = str(tmp_path / drive / "logos" / f"{title} ({year}).png")
        return {"title": title, "year": year, "tmdb_id": tmdb_id, "tvdb_id": tvdb_id, "imdb_id": None,
                "normalized_title": normalize_titles(title), "type": None,
                "files": [logo], "slots": {"poster": None, "logo": logo, "seasons": {}}}

    final, index = [], create_new_empty_index()
    merge_assets([art_box("Adventures of the Gummi Bears", 1985, 77, "a", tvdb_id=5)], final, index,
                 log_new=False, tmdb_year_guard=True)
    merge_assets([art_box("Stomp the Yard", 2007, 77, "b")], final, index,
                 log_new=False, tmdb_year_guard=True)
    assert len(final) == 2  # different years -> the shared tmdb number doesn't fuse them

    # Same item spelled differently on another drive (same year) still merges by id.
    merge_assets([art_box("Gummi Bears Adventures", 1985, 77, "c")], final, index,
                 log_new=False, tmdb_year_guard=True)
    assert len(final) == 2


def test_merge_slots_carries_incoming_runner_lists():
    """Runners already accumulated on the incoming box (artwork cross-drive merge) survive
    merging into the poster index box — the combined rename's outranked stats need them."""
    from util.posters.assets import merge_slots

    poster_box = {"slots": {"poster": "/p/A/x.jpg", "seasons": {}}}
    artwork_box = {"slots": {"poster": None, "logo": "/a/A/logos/x.png", "seasons": {}},
                   "slot_runners": {"logo": ["/a/B/logos/x.png"], "seasons": {}}}
    merge_slots(poster_box, artwork_box, None)

    assert poster_box["slots"]["logo"] == "/a/A/logos/x.png"
    assert poster_box["slot_runners"]["logo"] == ["/a/B/logos/x.png"]

    # Same when the target box has no slots yet (wholesale copy path).
    bare = {}
    merge_slots(bare, artwork_box, None)
    assert bare["slot_runners"]["logo"] == ["/a/B/logos/x.png"]


def test_apply_artwork_overrides_swaps_artwork_slot(test_db, tmp_path):
    """An artwork-domain override swaps logo/background/square slots to the chosen
    artwork drive; set scope covers every artwork slot the drive offers."""
    from models.artwork_drive import ArtworkDrive
    from models.poster_override import PosterOverride
    from services.asset_renamer import apply_poster_overrides

    a_root = tmp_path / "art-a"; b_root = tmp_path / "art-b"
    a_root.mkdir(); b_root.mkdir()
    test_db.add_all([
        ArtworkDrive(name="Art A", drive_id="art-a", subscribed=True, custom_path=str(a_root)),
        ArtworkDrive(name="Art B", drive_id="art-b", subscribed=True, custom_path=str(b_root)),
    ])
    test_db.commit()

    a_logo = str(a_root / "x" / "logos" / "M.png"); b_logo = str(b_root / "x" / "logos" / "M.png")
    a_bg = str(a_root / "x" / "backgrounds" / "M.jpg")
    box = {"slots": {"poster": None, "logo": a_logo, "background": a_bg, "seasons": {}},
           "slot_runners": {"logo": [b_logo]}}
    matched = {"collections": [], "movies": [{
        "title": "Movie One", "year": 2024, "tmdb_id": 9, "folder": "Movie One (2024)",
        "files": [], "asset_ref": box,
    }], "shows": []}

    test_db.add(PosterOverride(media_type="movie", tmdb_id=9, title="Movie One", year=2024,
                               domain="artwork", scope="slot", slot="logo", drive_id="art-b"))
    test_db.commit()

    assert apply_poster_overrides(test_db, matched) == 1
    assert box["slots"]["logo"] == b_logo
    assert box["slot_runners"]["logo"] == [a_logo]
    assert box["slots"]["background"] == a_bg  # untouched


def test_apply_poster_overrides_noop_without_matching_drive_file(test_db, tmp_path):
    from models.poster_override import PosterOverride
    from services.asset_renamer import apply_poster_overrides

    box, matched, mm, cl = _override_fixture(test_db, tmp_path)
    test_db.add(PosterOverride(media_type="show", tmdb_id=999, title="Other Show", year=2021,
                               scope="set", season=None, drive_id="cl-1"))
    test_db.commit()

    assert apply_poster_overrides(test_db, matched) == 0
    assert box["slots"]["poster"] == mm("Show One (2020).jpg")


def test_drive_usage_counts_outranked_matches(test_db, tmp_path, monkeypatch):
    """A lower-priority drive whose file matched but lost its slot to a higher-priority
    drive shows as 'outranked' in drive_usage, without winning anything itself."""
    from models.drive import Drive
    from util.data.normalization import normalize_titles

    mm_root = tmp_path / "mm"; cl_root = tmp_path / "cl"
    mm = _seed(mm_root, ["Movie One (2024).jpg"])
    cl = _seed(cl_root, ["Movie One (2024).jpg"])
    test_db.add_all([
        Drive(name="MM Drive", drive_id="mm-1", style_type="MM2K", subscribed=True, custom_path=str(mm_root)),
        Drive(name="CL Drive", drive_id="cl-1", style_type="CL2K", subscribed=True, custom_path=str(cl_root)),
    ])
    test_db.commit()

    win = mm["Movie One (2024).jpg"]; lost = cl["Movie One (2024).jpg"]
    box = {"title": "Movie One", "year": 2024, "tmdb_id": 1, "tvdb_id": None, "imdb_id": None,
           "normalized_title": normalize_titles("Movie One"), "type": "movies", "files": [win],
           "slots": {"poster": win, "seasons": {}},
           "slot_runners": {"poster": [lost]}}
    matched = _matched(movies=[{
        "title": "Movie One", "year": 2024, "tmdb_id": 1, "folder": "Movie One (2024)",
        "files": [win], "asset_ref": box,
    }])
    media = {"movies": [{"title": "Movie One", "year": 2024, "tmdb_id": 1, "folder": "Movie One (2024)"}],
             "shows": [], "collections": []}

    monkeypatch.setattr(
        "services.asset_renamer.get_assets_files",
        lambda source_dirs, per_dir_callback=None: ([{"title": "Movie One", "files": [win]}], {"m": []}),
    )
    monkeypatch.setattr("services.asset_renamer.match_assets_to_media", lambda *a, **k: matched)

    dest = tmp_path / "dest"; dest.mkdir()
    result = AssetRenamerService(test_db).rename_posters(
        source_dirs=[str(mm_root), str(cl_root)], destination_dir=str(dest),
        asset_folders=True, dry_run=False, media_dict=media,
    )

    assert result["success"] is True
    usage = {u["drive_id"]: u for u in result["stats"]["drive_usage"]}
    assert usage["mm-1"]["count"] == 1 and usage["mm-1"]["outranked"] == 0
    assert usage["cl-1"]["count"] == 0 and usage["cl-1"]["outranked"] == 1
    # Winners sort first even when another drive has more outranked matches.
    assert result["stats"]["drive_usage"][0]["drive_id"] == "mm-1"
    # The outranked item list names the media the loser matched (via the winning entry).
    outranked_items = result["stats"]["drive_outranked"]["cl-1"]
    assert [(i["title"], i["year"], i["type"]) for i in outranked_items] == [("Movie One", 2024, "movie")]
    assert "mm-1" not in result["stats"]["drive_outranked"]
    # Preview file paths: winners carry their own file, outranked items the loser's file.
    assert result["stats"]["style_fallbacks"]["MM2K"][0]["file"] == win
    assert outranked_items[0]["file"] == lost


def test_mark_processed_stamps_rows_by_drive_and_name_despite_stale_path(test_db, tmp_path, monkeypatch):
    """Processed-marking joins rows by (drive, file name) — the sync engine's row identity —
    so a row whose STORED path drifted from the scan's spelling (symlinks, moved storage)
    still gets stamped instead of staying 'unprocessed' forever."""
    from models.drive import Drive
    from models.poster import Poster
    from util.data.normalization import normalize_titles

    mm_root = tmp_path / "mm"
    mm = _seed(mm_root, ["Movie One (2024).jpg"])
    drive = Drive(name="MM Drive", drive_id="mm-1", style_type="MM2K", subscribed=True, custom_path=str(mm_root))
    row = Poster(drive_id="mm-1", file_name="Movie One (2024).jpg",
                 file_path="/old/stale/spelling/Movie One (2024).jpg")  # old exact-path lookup would miss
    test_db.add_all([drive, row])
    test_db.commit()

    path = mm["Movie One (2024).jpg"]
    matched = _matched(movies=[{
        "title": "Movie One", "year": 2024, "tmdb_id": 1, "folder": "Movie One (2024)",
        "files": [path],
        "asset_ref": {"title": "Movie One", "year": 2024, "tmdb_id": 1, "tvdb_id": None, "imdb_id": None,
                      "normalized_title": normalize_titles("Movie One"), "type": "movies", "files": [path]},
    }])
    media = {"movies": [{"title": "Movie One", "year": 2024, "tmdb_id": 1, "folder": "Movie One (2024)"}],
             "shows": [], "collections": []}

    monkeypatch.setattr(
        "services.asset_renamer.get_assets_files",
        lambda source_dirs, per_dir_callback=None: ([{"title": "Movie One", "files": [path]}], {"m": []}),
    )
    monkeypatch.setattr("services.asset_renamer.match_assets_to_media", lambda *a, **k: matched)

    dest = tmp_path / "dest"; dest.mkdir()
    result = AssetRenamerService(test_db).rename_posters(
        source_dirs=[str(mm_root)], destination_dir=str(dest),
        asset_folders=True, dry_run=False, media_dict=media,
    )

    assert result["success"] is True
    test_db.expire_all()
    assert test_db.query(Poster).filter(Poster.drive_id == "mm-1").first().last_processed is not None
    assert test_db.query(Drive).filter(Drive.drive_id == "mm-1").first().last_rename_processed is not None


def test_style_counts_unknown_for_file_outside_any_drive(test_db, tmp_path, monkeypatch):
    """A winner not under any known drive folder still lands in 'Unknown' rather than crashing."""
    from util.data.normalization import normalize_titles

    stray = _seed(tmp_path / "stray", ["Movie One (2024).jpg"])
    path = stray["Movie One (2024).jpg"]
    matched = _matched(movies=[{
        "title": "Movie One", "year": 2024, "tmdb_id": 1, "folder": "Movie One (2024)",
        "files": [path],
        "asset_ref": {"title": "Movie One", "year": 2024, "tmdb_id": 1, "tvdb_id": None, "imdb_id": None,
                      "normalized_title": normalize_titles("Movie One"), "type": "movies", "files": [path]},
    }])
    media = {"movies": [{"title": "Movie One", "year": 2024, "tmdb_id": 1, "folder": "Movie One (2024)"}],
             "shows": [], "collections": []}

    monkeypatch.setattr(
        "services.asset_renamer.get_assets_files",
        lambda source_dirs, per_dir_callback=None: ([{"title": "Movie One", "files": [path]}], {"m": []}),
    )
    monkeypatch.setattr("services.asset_renamer.match_assets_to_media", lambda *a, **k: matched)

    dest = tmp_path / "dest"; dest.mkdir()
    result = AssetRenamerService(test_db).rename_posters(
        source_dirs=[str(tmp_path / "stray")], destination_dir=str(dest),
        asset_folders=True, dry_run=False, media_dict=media,
    )

    assert result["stats"]["style_counts"] == {"Unknown": 1}
    assert result["stats"]["drive_usage"] == []


def test_artwork_bypasses_tmp_staging(test_db, tmp_path, monkeypatch):
    """With tmp/ staging on, the poster is staged in tmp/ but artwork goes straight to the real
    destination — so the border replacer (which only processes tmp/) never sees the artwork."""
    from util.data.construct import build_slots
    from util.data.normalization import normalize_titles

    posrc = tmp_path / "Movie One.jpg"; posrc.write_bytes(b"p")
    art = tmp_path / "art"; _seed(art, ["logo.png"])
    box = {"title": "Movie One", "year": 2024, "tmdb_id": 123, "tvdb_id": None, "imdb_id": None,
           "normalized_title": normalize_titles("Movie One"), "type": "movies",
           "files": [str(posrc)],
           "slots": build_slots(poster=str(posrc), logo=str(art / "logo.png"))}
    matched = {"collections": [], "shows": [],
               "movies": [{"title": "Movie One", "year": 2024, "tmdb_id": 123,
                           "folder": "Movie One (2024)", "files": [str(posrc)], "asset_ref": box}]}
    media = {"movies": [{"title": "Movie One", "year": 2024, "tmdb_id": 123, "folder": "Movie One (2024)"}], "shows": [], "collections": []}

    service = AssetRenamerService(test_db)
    monkeypatch.setattr("services.asset_renamer.get_assets_files", lambda source_dirs, per_dir_callback=None: ([{"title": "Movie One", "files": [str(posrc)]}], {"m": []}))
    monkeypatch.setattr("services.asset_renamer.match_assets_to_media", lambda *a, **k: matched)

    dest = tmp_path / "dest"; dest.mkdir()
    service.rename_posters(source_dirs=["/x"], destination_dir=str(dest), asset_folders=True,
                           dry_run=False, use_temp_folder=True, media_dict=media, artwork_boxes=[box])

    item = "Movie One (2024)"
    assert (dest / "tmp" / item / "poster.jpg").is_file()   # poster staged in tmp/
    assert (dest / item / "logo.png").is_file()             # artwork in the REAL dest
    assert not (dest / "tmp" / item / "logo.png").exists()  # never staged in tmp/


def test_missing_destination_is_created_with_tmp_staging(test_db, tmp_path, monkeypatch):
    """A first run has no destination yet, and tmp/ staging is always on for the poster pass —
    so it must create the destination, not refuse (Detect tells users to rename first)."""
    posrc = tmp_path / "Movie One.jpg"; posrc.write_bytes(b"p")
    matched = {"collections": [], "shows": [],
               "movies": [{"title": "Movie One", "year": 2024, "tmdb_id": 123,
                           "folder": "Movie One (2024)", "files": [str(posrc)]}]}
    media = {"movies": [{"title": "Movie One", "year": 2024, "tmdb_id": 123, "folder": "Movie One (2024)"}],
             "shows": [], "collections": []}

    monkeypatch.setattr("services.asset_renamer.get_assets_files", lambda source_dirs, per_dir_callback=None: ([{"title": "Movie One", "files": [str(posrc)]}], {"m": []}))
    monkeypatch.setattr("services.asset_renamer.match_assets_to_media", lambda *a, **k: matched)

    dest = tmp_path / "config" / "posters" / "assets"  # nothing in this chain exists
    result = AssetRenamerService(test_db).rename_posters(
        source_dirs=["/x"], destination_dir=str(dest), asset_folders=True,
        dry_run=False, use_temp_folder=True, media_dict=media,
    )

    assert result["success"]
    assert (dest / "tmp" / "Movie One (2024)" / "poster.jpg").is_file()


def test_placement_without_artwork_index_is_poster_only(test_db, tmp_path):
    # No artwork index -> unchanged poster-only behavior (the default path).
    src = tmp_path / "src"; f = _seed(src, ["Inception (2010).jpg"])
    m = _matched(movies=[{"title": "Inception", "year": 2010, "folder": "Inception (2010)", "files": [f["Inception (2010).jpg"]]}])
    svc = AssetRenamerService(test_db)
    dest = tmp_path / "dest"; dest.mkdir()
    svc.rename_files(m, str(dest), action_type="copy", asset_folders=True, dry_run=False)
    item = dest / "Inception (2010)"
    assert [p.name for p in item.iterdir()] == ["poster.jpg"]


class _FakeTmdbResponse:
    def __init__(self, payload):
        self._payload = payload

    def raise_for_status(self):
        pass

    def json(self):
        return self._payload


def test_enrich_collections_with_tmdb_matches_and_skips(test_db, monkeypatch):
    test_db.add(Setting(key="tmdb_api_key", value="fake-key"))
    test_db.commit()

    service = AssetRenamerService(test_db)

    calls = []

    def fake_get(url, params=None, timeout=None):
        query = (params or {}).get("query", "")
        calls.append(query)
        if "john wick" in query.lower():
            return _FakeTmdbResponse(
                {"results": [{"id": 404, "name": "John Wick Collection", "poster_path": "/jw.jpg"}]}
            )
        return _FakeTmdbResponse({"results": []})

    monkeypatch.setattr("services.tmdb.requests.get", fake_get)

    media_dict = {
        "movies": [],
        "shows": [],
        "collections": [
            {"type": "collections", "title": "John Wick", "tmdb_id": None},
            {"type": "collections", "title": "My Favorites", "tmdb_id": None},
            {"type": "collections", "title": "Already Linked", "tmdb_id": 999},
        ],
    }

    service._enrich_collections_with_tmdb(media_dict)

    matched, custom, preset = media_dict["collections"]
    # The id lands on tmdb_id_ref (display-only), NOT tmdb_id, so the poster
    # matcher — which branches on media["tmdb_id"] — is left untouched.
    assert matched["tmdb_id_ref"] == 404
    assert not matched.get("tmdb_id")
    assert matched["poster_url"] == "https://image.tmdb.org/t/p/w185/jw.jpg"
    assert not custom.get("tmdb_id_ref")
    assert not custom.get("tmdb_id")
    assert not custom.get("poster_url")
    # A collection that already had an id is not re-queried.
    assert preset["tmdb_id"] == 999
    assert "Already Linked" not in calls

    # Both the positive and negative result are cached for the next run.
    cache_setting = get_setting(test_db, "poster_collection_tmdb_cache")
    assert cache_setting is not None and cache_setting.value


def _tmdb_collections(monkeypatch, answers):
    """Answer TMDB from ``answers`` ({(path, the query or None): payload}); returns what was asked."""
    asked = []

    def fake_get(url, params=None, timeout=None):
        path = url.split("/3", 1)[1]
        sent = {k: v for k, v in (params or {}).items() if k != "api_key"}
        asked.append((path, sent))
        return _FakeTmdbResponse(answers.get((path, sent.get("query")), {"results": []}))

    monkeypatch.setattr("services.tmdb.requests.get", fake_get)
    return asked


def _tmdb_waits(monkeypatch):
    """Skip the waits before a TMDB request is sent again, and return them."""
    waits = []
    monkeypatch.setattr("core.rate_limiter.tmdb_bucket.acquire", lambda: None)  # its own waits are not the ones looked at here
    monkeypatch.setattr("services.tmdb.time.sleep", waits.append)
    return waits


def _german_collection(**extra):
    return {"type": "collections", "title": "Der Pate Filmreihe", "server_title": "Der Pate Filmreihe", "language": "de-DE",
            "alternate_titles": ["Pate Filmreihe", "Der Pate Filmreihe Collection"],
            "normalized_alternate_titles": ["patefilmreihe", "derpatefilmreihecollection"], **extra}


def test_a_collection_is_looked_up_in_its_librarys_language_and_gains_tmdbs_english_name(test_db, monkeypatch):
    test_db.add(Setting(key="tmdb_api_key", value="fake-key"))
    test_db.commit()
    asked = _tmdb_collections(monkeypatch, {
        ("/search/collection", "Der Pate Filmreihe"): {"results": [{"id": 230, "name": "Der Pate Filmreihe", "poster_path": "/de.jpg"}]},
        ("/collection/230", None): {"id": 230, "name": "The Godfather Collection", "poster_path": "/en.jpg"},
    })
    collection = _german_collection()

    AssetRenamerService(test_db)._enrich_collections_with_tmdb({"collections": [collection]})

    assert asked == [
        ("/search/collection", {"query": "Der Pate Filmreihe", "include_adult": "false", "language": "de-DE"}),
        ("/collection/230", {"language": "en-US"}),
    ]
    assert collection["tmdb_id_ref"] == 230 and not collection.get("tmdb_id")
    assert collection["poster_url"] == "https://image.tmdb.org/t/p/w185/de.jpg"
    # The drives name the poster TMDB's English way, with or without "The" and "Collection"
    assert collection["alternate_titles"][2:] == ["The Godfather Collection", "Godfather Collection", "The Godfather", "Godfather"]
    assert collection["normalized_alternate_titles"][2:] == ["thegodfathercollection", "godfathercollection", "thegodfather", "godfather"]
    cache = json.loads(get_setting(test_db, "poster_collection_tmdb_cache").value)
    assert cache == {"derpatefilmreihe": {"tmdb_id": 230, "poster_url": "https://image.tmdb.org/t/p/w185/de.jpg",
                                          "asked": "de-DE", "name": "The Godfather Collection"}}

    # The next run takes all of it from the cache
    asked.clear()
    again = _german_collection()
    AssetRenamerService(test_db)._enrich_collections_with_tmdb({"collections": [again]})
    assert asked == []
    assert again["tmdb_id_ref"] == 230 and "The Godfather Collection" in again["alternate_titles"]


def test_a_collection_is_looked_up_under_the_name_its_server_writes(test_db, monkeypatch):
    test_db.add(Setting(key="tmdb_api_key", value="fake-key"))
    test_db.commit()
    asked = _tmdb_collections(monkeypatch, {
        ("/search/collection", "ゴッドファーザー シリーズ"): {"results": [{"id": 230, "name": "ゴッドファーザー シリーズ"}]},
        ("/collection/230", None): {"id": 230, "name": "The Godfather Collection", "poster_path": "/en.jpg"},
    })
    collection = {"type": "collections", "title": "gotsudohuaza shirizu", "server_title": "ゴッドファーザー シリーズ", "language": "ja-JP"}

    AssetRenamerService(test_db)._enrich_collections_with_tmdb({"collections": [collection]})

    assert asked[0] == ("/search/collection", {"query": "ゴッドファーザー シリーズ", "include_adult": "false", "language": "ja-JP"})
    assert collection["tmdb_id_ref"] == 230
    assert collection["poster_url"] == "https://image.tmdb.org/t/p/w185/en.jpg"  # the search named no poster
    assert "The Godfather Collection" in collection["alternate_titles"]


def test_a_collection_named_in_english_in_a_library_of_another_language_is_still_found(test_db, monkeypatch):
    """Made by hand or by a tool such as Kometa: "Harry Potter" in a German library. Asked in German,
    TMDB answers "Harry Potter Filmreihe", which is not its name."""
    test_db.add(Setting(key="tmdb_api_key", value="fake-key"))
    test_db.commit()
    asked = []

    def fake_get(url, params=None, timeout=None):
        sent = {k: v for k, v in (params or {}).items() if k != "api_key"}
        asked.append((url.split("/3", 1)[1], sent))
        name = "Harry Potter Filmreihe" if sent.get("language") == "de-DE" else "Harry Potter Collection"
        return _FakeTmdbResponse({"results": [{"id": 1241, "name": name, "poster_path": "/hp.jpg"}]})

    monkeypatch.setattr("services.tmdb.requests.get", fake_get)
    collection = {"type": "collections", "title": "Harry Potter", "server_title": "Harry Potter", "language": "de-DE",
                  "alternate_titles": ["Harry Potter Collection"], "normalized_alternate_titles": ["harrypottercollection"]}

    AssetRenamerService(test_db)._enrich_collections_with_tmdb({"collections": [collection]})

    assert asked == [
        ("/search/collection", {"query": "Harry Potter", "include_adult": "false", "language": "de-DE"}),
        ("/search/collection", {"query": "Harry Potter", "include_adult": "false"}),
    ]  # its name is the English one already, so no third request for that
    assert collection["tmdb_id_ref"] == 1241
    assert collection["alternate_titles"] == ["Harry Potter Collection"]
    assert json.loads(get_setting(test_db, "poster_collection_tmdb_cache").value) == {
        "harrypotter": {"tmdb_id": 1241, "poster_url": "https://image.tmdb.org/t/p/w185/hp.jpg"}}


_MUMMY_SEARCH = {"results": [{"id": 221544, "name": "木乃伊（系列）", "poster_path": "/universal.jpg"},
                             {"id": 1733, "name": "木乃伊（系列）", "poster_path": "/mummy.jpg"},
                             {"id": 138965, "name": "木乃伊（Hammer系列）"}]}
_MUMMY_COLLECTIONS = {
    ("/collection/221544", None): {"id": 221544, "name": "The Mummy (Universal) Collection", "parts": [{"id": 15849}, {"id": 31498}]},
    ("/collection/1733", None): {"id": 1733, "name": "The Mummy Collection", "parts": [{"id": 564}, {"id": 1734}, {"id": 1735}]},
}


def _mummy_collection(service, movies, language="zh-CN"):
    """A collection named as two TMDB collections are, on a server that lists ``movies`` in it."""
    def listed():
        if isinstance(movies, Exception):
            raise movies
        return set(movies)

    service._collection_movies[("Plex (Movies)", "munaiyixilie")] = listed
    return {"type": "collections", "title": "Mu Nai Yi (Xi Lie )", "normalized_title": "munaiyixilie", "server_title": "木乃伊（系列）",
            "language": language, "instance": "Plex (Movies)"}


def test_of_two_tmdb_collections_under_one_name_the_one_its_movies_are_part_of_is_taken(test_db, monkeypatch):
    """TMDB lists "The Mummy (Universal) Collection" first; the library holds the 1999 films."""
    test_db.add(Setting(key="tmdb_api_key", value="fake-key"))
    test_db.commit()
    asked = _tmdb_collections(monkeypatch, {("/search/collection", "木乃伊（系列）"): _MUMMY_SEARCH, **_MUMMY_COLLECTIONS})
    service = AssetRenamerService(test_db)
    collection = _mummy_collection(service, {564, 1734, 1735})

    service._enrich_collections_with_tmdb({"collections": [collection]})

    assert asked == [
        ("/search/collection", {"query": "木乃伊（系列）", "include_adult": "false", "language": "zh-CN"}),
        ("/collection/221544", {"language": "en-US"}),
        ("/collection/1733", {"language": "en-US"}),
    ]  # the English name came with the second of them
    assert collection["tmdb_id_ref"] == 1733
    assert collection["poster_url"] == "https://image.tmdb.org/t/p/w185/mummy.jpg"
    assert "The Mummy Collection" in collection["alternate_titles"]
    assert "The Mummy (Universal) Collection" not in collection["alternate_titles"]
    assert json.loads(get_setting(test_db, "poster_collection_tmdb_cache").value) == {
        "munaiyixilie": {"tmdb_id": 1733, "poster_url": "https://image.tmdb.org/t/p/w185/mummy.jpg", "asked": "zh-CN", "name": "The Mummy Collection"}}

    # The next run asks neither TMDB nor the server
    asked.clear()
    again = AssetRenamerService(test_db)
    collection = _mummy_collection(again, AssertionError("the server must not be asked"))
    again._enrich_collections_with_tmdb({"collections": [collection]})
    assert asked == [] and collection["tmdb_id_ref"] == 1733


def test_the_other_library_gets_the_other_collection_of_that_name(test_db, monkeypatch):
    test_db.add(Setting(key="tmdb_api_key", value="fake-key"))
    test_db.commit()
    _tmdb_collections(monkeypatch, {("/search/collection", "木乃伊（系列）"): _MUMMY_SEARCH, **_MUMMY_COLLECTIONS})
    service = AssetRenamerService(test_db)
    collection = _mummy_collection(service, {15849, 31498})

    service._enrich_collections_with_tmdb({"collections": [collection]})

    assert collection["tmdb_id_ref"] == 221544
    assert "The Mummy (Universal) Collection" in collection["alternate_titles"]


@pytest.mark.parametrize("movies", [set(), {603}, {564, 15849}])
def test_a_shared_name_its_movies_do_not_settle_stays_a_custom_collection(test_db, monkeypatch, movies):
    """No movie with a TMDB id, none that either collection holds, or movies of both."""
    test_db.add(Setting(key="tmdb_api_key", value="fake-key"))
    test_db.commit()
    asked = _tmdb_collections(monkeypatch, {("/search/collection", "木乃伊（系列）"): _MUMMY_SEARCH, **_MUMMY_COLLECTIONS})
    service = AssetRenamerService(test_db)
    collection = _mummy_collection(service, movies)

    service._enrich_collections_with_tmdb({"collections": [collection]})

    assert not collection.get("tmdb_id_ref") and not collection.get("alternate_titles")
    assert json.loads(get_setting(test_db, "poster_collection_tmdb_cache").value) == {"munaiyixilie": {"tmdb_id": None, "poster_url": None, "asked": "zh-CN"}}

    asked.clear()
    again = AssetRenamerService(test_db)
    again._enrich_collections_with_tmdb({"collections": [_mummy_collection(again, movies)]})
    assert asked == []  # remembered, like any other miss


def test_a_shared_name_is_not_settled_while_the_server_does_not_list_the_movies(test_db, monkeypatch):
    test_db.add(Setting(key="tmdb_api_key", value="fake-key"))
    test_db.commit()
    asked = _tmdb_collections(monkeypatch, {("/search/collection", "木乃伊（系列）"): _MUMMY_SEARCH, **_MUMMY_COLLECTIONS})
    service = AssetRenamerService(test_db)
    collection = _mummy_collection(service, ConnectionError("down"))

    service._enrich_collections_with_tmdb({"collections": [collection]})

    assert not collection.get("tmdb_id_ref")
    assert [path for path, _ in asked] == ["/search/collection"]  # neither collection is read: there is nothing to compare
    assert get_setting(test_db, "poster_collection_tmdb_cache") is None  # nothing is remembered, so the next run asks again

    again = AssetRenamerService(test_db)
    collection = _mummy_collection(again, {564})
    again._enrich_collections_with_tmdb({"collections": [collection]})
    assert collection["tmdb_id_ref"] == 1733


def test_a_shared_name_is_not_settled_for_a_collection_no_server_listed(test_db, monkeypatch):
    test_db.add(Setting(key="tmdb_api_key", value="fake-key"))
    test_db.commit()
    _tmdb_collections(monkeypatch, {("/search/collection", "木乃伊（系列）"): _MUMMY_SEARCH, **_MUMMY_COLLECTIONS})
    collection = {"type": "collections", "title": "Mu Nai Yi (Xi Lie )", "normalized_title": "munaiyixilie", "server_title": "木乃伊（系列）", "language": "zh-CN"}

    AssetRenamerService(test_db)._enrich_collections_with_tmdb({"collections": [collection]})

    assert not collection.get("tmdb_id_ref")
    assert get_setting(test_db, "poster_collection_tmdb_cache") is None


def test_a_shared_english_name_is_settled_the_same_way(test_db, monkeypatch):
    test_db.add(Setting(key="tmdb_api_key", value="fake-key"))
    test_db.commit()
    asked = _tmdb_collections(monkeypatch, {
        ("/search/collection", "Fall"): {"results": [{"id": 1, "name": "Fall Collection", "poster_path": "/one.jpg"}, {"id": 2, "name": "Fall Collection"}]},
        ("/collection/1", None): {"id": 1, "name": "Fall Collection", "parts": [{"id": 10}]},
        ("/collection/2", None): {"id": 2, "name": "Fall Collection", "poster_path": "/two.jpg", "parts": [{"id": 985939}, {"id": 1101412}]},
    })
    service = AssetRenamerService(test_db)
    service._collection_movies[("Plex (Movies)", "fall")] = lambda: {985939, 1101412}
    collection = {"type": "collections", "title": "Fall", "normalized_title": "fall", "server_title": "Fall", "language": "en-US", "instance": "Plex (Movies)",
                  "alternate_titles": ["Fall Collection"], "normalized_alternate_titles": ["fallcollection"]}

    service._enrich_collections_with_tmdb({"collections": [collection]})

    assert [path for path, _ in asked] == ["/search/collection", "/collection/1", "/collection/2"]
    assert collection["tmdb_id_ref"] == 2 and collection["alternate_titles"] == ["Fall Collection"]
    # Kept in the shape an English library's answer always had; its search result named no poster
    assert json.loads(get_setting(test_db, "poster_collection_tmdb_cache").value) == {
        "fall": {"tmdb_id": 2, "poster_url": "https://image.tmdb.org/t/p/w185/two.jpg"}}


def test_the_language_tmdb_is_asked_in_is_the_librarys_unless_that_is_english_or_unknown():
    from services.asset_renamer import _tmdb_language

    assert [_tmdb_language(code) for code in ("de-DE", "de", "ja-JP", "de_DE", " zh-TW ")] == ["de-DE", "de", "ja-JP", "de-DE", "zh-TW"]
    assert [_tmdb_language(code) for code in ("", None, "en", "en-US", "EN-gb", "en_GB")] == [""] * 6


@pytest.mark.parametrize("language", ["", "en", "en-US", "en_GB"])
def test_an_english_librarys_collection_is_asked_for_and_cached_as_before(test_db, monkeypatch, language):
    test_db.add(Setting(key="tmdb_api_key", value="fake-key"))
    test_db.commit()
    asked = _tmdb_collections(monkeypatch, {
        ("/search/collection", "John Wick"): {"results": [{"id": 404, "name": "John Wick Collection", "poster_path": "/jw.jpg"}]},
    })
    collection = {"type": "collections", "title": "John Wick", "server_title": "John Wick", "language": language,
                  "alternate_titles": ["John Wick Collection"], "normalized_alternate_titles": ["johnwickcollection"]}

    AssetRenamerService(test_db)._enrich_collections_with_tmdb({"collections": [collection]})

    assert asked == [("/search/collection", {"query": "John Wick", "include_adult": "false"})]
    assert collection["tmdb_id_ref"] == 404
    assert collection["alternate_titles"] == ["John Wick Collection"]
    assert json.loads(get_setting(test_db, "poster_collection_tmdb_cache").value) == {
        "johnwick": {"tmdb_id": 404, "poster_url": "https://image.tmdb.org/t/p/w185/jw.jpg"}}


def test_a_remembered_miss_is_asked_again_once_in_the_librarys_language(test_db, monkeypatch):
    """Before the lookup sent a language, every collection of a German library was remembered as not found."""
    test_db.add(Setting(key="tmdb_api_key", value="fake-key"))
    test_db.add(Setting(key="poster_collection_tmdb_cache", value=json.dumps({
        "derpatefilmreihe": {"tmdb_id": None, "poster_url": None},
        "meinefavoriten": {"tmdb_id": None, "poster_url": None},
        "myfavorites": {"tmdb_id": None, "poster_url": None},
    })))
    test_db.commit()
    asked = _tmdb_collections(monkeypatch, {
        ("/search/collection", "Der Pate Filmreihe"): {"results": [{"id": 230, "name": "Der Pate Filmreihe"}]},
        ("/collection/230", None): {"id": 230, "name": "The Godfather Collection"},
    })

    def collections():
        return [_german_collection(),
                {"type": "collections", "title": "Meine Favoriten", "server_title": "Meine Favoriten", "language": "de-DE"},
                {"type": "collections", "title": "My Favorites", "server_title": "My Favorites", "language": "en-US"}]

    first = collections()
    AssetRenamerService(test_db)._enrich_collections_with_tmdb({"collections": first})
    assert asked == [
        ("/search/collection", {"query": "Der Pate Filmreihe", "include_adult": "false", "language": "de-DE"}),
        ("/collection/230", {"language": "en-US"}),
        ("/search/collection", {"query": "Meine Favoriten", "include_adult": "false", "language": "de-DE"}),
        ("/search/collection", {"query": "Meine Favoriten", "include_adult": "false"}),
    ]  # the English library's miss stands
    assert [c.get("tmdb_id_ref") for c in first] == [230, None, None]

    asked.clear()
    AssetRenamerService(test_db)._enrich_collections_with_tmdb({"collections": collections()})
    assert asked == []  # a miss in the library's language is remembered too


def test_a_collection_its_server_names_the_tmdb_id_of_keeps_that_id(test_db, monkeypatch):
    test_db.add(Setting(key="tmdb_api_key", value="fake-key"))
    test_db.commit()
    asked = _tmdb_collections(monkeypatch, {
        ("/collection/230", None): {"id": 230, "name": "The Godfather Collection", "poster_path": "/en.jpg"},
    })
    collection = _german_collection(tmdb_id_ref=230)

    AssetRenamerService(test_db)._enrich_collections_with_tmdb({"collections": [collection]})

    assert asked == [("/collection/230", {"language": "en-US"})]  # no search by name
    assert collection["tmdb_id_ref"] == 230
    assert collection["poster_url"] == "https://image.tmdb.org/t/p/w185/en.jpg"
    assert "The Godfather Collection" in collection["alternate_titles"]
    assert json.loads(get_setting(test_db, "poster_collection_tmdb_cache").value) == {
        "tmdb:230": {"tmdb_id": 230, "poster_url": "https://image.tmdb.org/t/p/w185/en.jpg", "name": "The Godfather Collection"}}


def test_an_english_name_tmdb_did_not_give_is_asked_for_again_on_the_next_run(test_db, monkeypatch):
    test_db.add(Setting(key="tmdb_api_key", value="fake-key"))
    test_db.commit()
    import requests

    answers = {("/search/collection", "Der Pate Filmreihe"): {"results": [{"id": 230, "name": "Der Pate Filmreihe"}]}}
    asked = []

    def fake_get(url, params=None, timeout=None):
        path = url.split("/3", 1)[1]
        asked.append(path)
        if (path, (params or {}).get("query")) not in answers:
            raise requests.ConnectionError("down")
        return _FakeTmdbResponse(answers[(path, (params or {}).get("query"))])

    monkeypatch.setattr("services.tmdb.requests.get", fake_get)
    _tmdb_waits(monkeypatch)
    collection = _german_collection()
    AssetRenamerService(test_db)._enrich_collections_with_tmdb({"collections": [collection]})
    assert asked == ["/search/collection", *["/collection/230"] * 3]
    assert collection["tmdb_id_ref"] == 230 and len(collection["alternate_titles"]) == 2
    assert collection["tmdb_unanswered"] is True  # without that name the drives may not match it

    answers[("/collection/230", None)] = {"id": 230, "name": "The Godfather Collection"}
    asked.clear()
    again = _german_collection()
    AssetRenamerService(test_db)._enrich_collections_with_tmdb({"collections": [again]})
    assert asked == ["/collection/230"]
    assert "The Godfather Collection" in again["alternate_titles"] and "tmdb_unanswered" not in again


def test_a_search_tmdb_did_not_answer_is_not_remembered_as_a_miss(test_db, monkeypatch):
    """A timeout used to be kept as "not on TMDB" until the collection was renamed."""
    test_db.add(Setting(key="tmdb_api_key", value="fake-key"))
    test_db.add(Setting(key="poster_collection_tmdb_cache", value=json.dumps({"derpatefilmreihe": {"tmdb_id": None, "poster_url": None}})))
    test_db.commit()
    import requests

    down = True
    asked = []

    def fake_get(url, params=None, timeout=None):
        asked.append((params or {}).get("query"))
        if down:
            raise requests.ConnectionError("down")
        return _FakeTmdbResponse({"results": [{"id": 404, "name": "John Wick Collection", "poster_path": "/jw.jpg"}]} if "John Wick" in asked[-1] else {"results": []})

    monkeypatch.setattr("services.tmdb.requests.get", fake_get)
    _tmdb_waits(monkeypatch)

    def collections():
        return [{"type": "collections", "title": "John Wick", "server_title": "John Wick", "language": "en-US"}, _german_collection()]

    first = collections()
    AssetRenamerService(test_db)._enrich_collections_with_tmdb({"collections": first})
    assert asked == [*["John Wick"] * 3, *["Der Pate Filmreihe"] * 3]
    assert [c.get("tmdb_id_ref") for c in first] == [None, None]
    assert [c.get("tmdb_unanswered") for c in first] == [True, True]
    # Nothing new is kept, and the miss from before the lookup sent a language still waits for its one retry
    assert json.loads(get_setting(test_db, "poster_collection_tmdb_cache").value) == {"derpatefilmreihe": {"tmdb_id": None, "poster_url": None}}

    down = False
    asked.clear()
    again = collections()
    AssetRenamerService(test_db)._enrich_collections_with_tmdb({"collections": again})
    assert asked == ["John Wick", "Der Pate Filmreihe", "Der Pate Filmreihe"]  # the German one in German, then in English
    assert [c.get("tmdb_id_ref") for c in again] == [404, None]
    assert not any("tmdb_unanswered" in c for c in again)  # "not on TMDB" is an answer
    assert json.loads(get_setting(test_db, "poster_collection_tmdb_cache").value) == {
        "johnwick": {"tmdb_id": 404, "poster_url": "https://image.tmdb.org/t/p/w185/jw.jpg"},
        "derpatefilmreihe": {"tmdb_id": None, "poster_url": None, "asked": "de-DE"},
    }


@pytest.mark.parametrize("failing", ["/search/collection", "/collection/230"])
def test_a_collection_lookup_tmdb_fails_once_is_sent_again_in_the_same_run(test_db, monkeypatch, failing):
    test_db.add(Setting(key="tmdb_api_key", value="fake-key"))
    test_db.commit()
    import requests

    answers = {"/search/collection": {"results": [{"id": 230, "name": "Der Pate Filmreihe"}]},
               "/collection/230": {"id": 230, "name": "The Godfather Collection"}}
    asked, waits = [], _tmdb_waits(monkeypatch)

    def fake_get(url, params=None, timeout=None):
        path = url.split("/3", 1)[1]
        asked.append(path)
        if path == failing and asked.count(path) == 1:
            raise requests.exceptions.ReadTimeout("slow")
        return _FakeTmdbResponse(answers[path])

    monkeypatch.setattr("services.tmdb.requests.get", fake_get)
    collection = _german_collection()
    AssetRenamerService(test_db)._enrich_collections_with_tmdb({"collections": [collection]})

    assert asked.count(failing) == 2 and len(asked) == 3 and waits == [0.5]
    assert collection["tmdb_id_ref"] == 230 and "The Godfather Collection" in collection["alternate_titles"]
    assert "tmdb_unanswered" not in collection


def _sagas(count):
    return [{"type": "collections", "title": f"Saga {n}", "server_title": f"Saga {n}", "language": "en-US"} for n in range(count)]


def test_once_tmdb_did_not_answer_eight_requests_in_a_row_the_rest_of_the_run_is_not_sent(test_db, monkeypatch):
    test_db.add(Setting(key="tmdb_api_key", value="fake-key"))
    test_db.add(Setting(key="poster_collection_tmdb_cache", value=json.dumps({"saga11": {"tmdb_id": 11, "poster_url": None}})))
    test_db.commit()
    import requests

    down = True
    sends, warned = [], []

    def fake_get(url, params=None, timeout=None):
        sends.append((params or {}).get("query"))
        if down:
            raise requests.exceptions.ConnectTimeout("no route")
        return _FakeTmdbResponse({"results": []})

    monkeypatch.setattr("services.tmdb.requests.get", fake_get)
    monkeypatch.setattr("services.asset_renamer.log_warning", lambda tag, text, **context: warned.append(text))
    _tmdb_waits(monkeypatch)
    service = AssetRenamerService(test_db)

    first = _sagas(12)
    service._enrich_collections_with_tmdb({"collections": first})
    assert sends == [f"Saga {n}" for n in range(8) for _ in range(3)]  # eight lookups, each sent three times
    assert [c.get("tmdb_unanswered") for c in first] == [True] * 11 + [None]
    assert first[11]["tmdb_id_ref"] == 11  # an answer saved earlier needs no TMDB
    assert warned == ["TMDB did not answer 8 requests in a row, so 3 collection(s) were not asked about this run"]
    assert list(json.loads(get_setting(test_db, "poster_collection_tmdb_cache").value)) == ["saga11"]

    down = False
    sends.clear()
    warned.clear()
    again = _sagas(12)
    service._enrich_collections_with_tmdb({"collections": again})
    assert sends == [f"Saga {n}" for n in range(11)] and not warned  # the next run starts counting again
    assert not any("tmdb_unanswered" in c for c in again)


@pytest.mark.parametrize("answer", ["not on TMDB", "a 404"])
def test_an_answer_from_tmdb_starts_the_count_of_failures_again(test_db, monkeypatch, answer):
    test_db.add(Setting(key="tmdb_api_key", value="fake-key"))
    test_db.commit()
    import requests

    class Missing:
        status_code = 404

        def raise_for_status(self):
            raise requests.HTTPError("404 Not Found")

    sends = []

    def fake_get(url, params=None, timeout=None):
        sends.append((params or {}).get("query"))
        if sends[-1] != "Saga 7":
            raise requests.ConnectionError("down")
        return _FakeTmdbResponse({"results": []}) if answer == "not on TMDB" else Missing()

    monkeypatch.setattr("services.tmdb.requests.get", fake_get)
    _tmdb_waits(monkeypatch)
    collections = _sagas(15)
    AssetRenamerService(test_db)._enrich_collections_with_tmdb({"collections": collections})

    # Seven without an answer, one answer, seven more: never eight in a row, so every one is sent
    assert sorted(set(sends), key=sends.index) == [f"Saga {n}" for n in range(15)]
    assert sends.count("Saga 6") == 3 and sends.count("Saga 7") == 1 and sends.count("Saga 14") == 3


def test_enrich_collections_with_tmdb_noops_without_api_key(test_db, monkeypatch):
    service = AssetRenamerService(test_db)

    def fail_get(*args, **kwargs):  # pragma: no cover - must not be called
        raise AssertionError("TMDB should not be queried without an API key")

    monkeypatch.setattr("services.tmdb.requests.get", fail_get)

    media_dict = {
        "movies": [],
        "shows": [],
        "collections": [{"type": "collections", "title": "John Wick", "tmdb_id": None}],
    }
    service._enrich_collections_with_tmdb(media_dict)
    assert not media_dict["collections"][0].get("tmdb_id")
    assert not media_dict["collections"][0].get("tmdb_id_ref")


def test_rename_posters_fails_when_no_assets_found(test_db, monkeypatch):
    service = AssetRenamerService(test_db)

    monkeypatch.setattr("services.asset_renamer.get_assets_files", lambda source_dirs, per_dir_callback=None: ([], {}))

    result = service.rename_posters(
        source_dirs=["/tmp/source"],
        destination_dir="/tmp/dest",
        dry_run=True,
    )

    assert result["success"] is False
    assert result["error"] == "No assets found in the source directories"


def test_rename_posters_fails_when_no_media_found(test_db, monkeypatch):
    service = AssetRenamerService(test_db)

    assets = [
        {
            "title": "Movie One",
            "year": 2024,
            "files": ["/tmp/source/Movie One.jpg"],
            "folder": "Movie One (2024)",
        }
    ]

    monkeypatch.setattr("services.asset_renamer.get_assets_files", lambda source_dirs, per_dir_callback=None: (assets, {"m": assets}))
    monkeypatch.setattr(service, "get_media_from_instances", lambda **kwargs: {"movies": [], "shows": [], "collections": []})

    result = service.rename_posters(
        source_dirs=["/tmp/source"],
        destination_dir="/tmp/dest",
        dry_run=True,
    )

    assert result["success"] is False
    assert "No media found" in result["error"]


def test_rename_posters_fails_when_no_assets_match_media(test_db, monkeypatch):
    service = AssetRenamerService(test_db)

    assets = [
        {
            "title": "Movie One",
            "year": 2024,
            "files": ["/tmp/source/Movie One.jpg"],
            "folder": "Movie One (2024)",
        }
    ]
    media = {
        "movies": [{"title": "Different Movie", "year": 2024, "folder": "Different Movie (2024)", "tmdb_id": 123}],
        "shows": [],
        "collections": [],
    }

    monkeypatch.setattr("services.asset_renamer.get_assets_files", lambda source_dirs, per_dir_callback=None: (assets, {"m": assets}))
    monkeypatch.setattr(service, "get_media_from_instances", lambda **kwargs: media)
    monkeypatch.setattr(
        "services.asset_renamer.match_assets_to_media",
        lambda media_dict, prefix_index, strict_folder_match=False, **k: {"movies": [], "shows": [], "collections": []},
    )

    result = service.rename_posters(
        source_dirs=["/tmp/source"],
        destination_dir="/tmp/dest",
        dry_run=True,
    )

    assert result["success"] is False
    assert "No assets matched to media" in result["error"]


def test_rename_posters_successful_flow_returns_stats(test_db, monkeypatch):
    service = AssetRenamerService(test_db)

    assets = [
        {
            "title": "Movie One",
            "year": 2024,
            "files": ["/tmp/source/Movie One.jpg"],
            "folder": "Movie One (2024)",
        }
    ]
    media = {
        "movies": [{"title": "Movie One", "year": 2024, "folder": "Movie One (2024)", "tmdb_id": 123}],
        "shows": [],
        "collections": [],
    }
    matched_assets = {
        "movies": [
            {
                "title": "Movie One",
                "year": 2024,
                "folder": "Movie One (2024)",
                "files": ["/tmp/source/Movie One.jpg"],
            }
        ],
        "shows": [],
        "collections": [],
    }

    monkeypatch.setattr("services.asset_renamer.get_assets_files", lambda source_dirs, per_dir_callback=None: (assets, {"m": assets}))
    monkeypatch.setattr(service, "get_media_from_instances", lambda **kwargs: media)
    monkeypatch.setattr(
        "services.asset_renamer.match_assets_to_media",
        lambda media_dict, prefix_index, strict_folder_match=False, **k: matched_assets,
    )
    monkeypatch.setattr(
        service,
        "rename_files",
        lambda matched_assets, destination_dir, action_type, asset_folders, dry_run, progress_callback=None, artwork_index=None, artwork_destination=None, artwork_slot_filter=None: (
            {"movies": [{"title": "Movie One", "year": 2024, "folder": "Movie One (2024)", "messages": ["renamed"]}], "shows": [], "collections": []},
            ["/tmp/dest/Movie One (2024)/poster.jpg"],
            ["/tmp/source/Movie One.jpg"],
            {"/tmp/dest/Movie One (2024)/poster.jpg": ("/tmp/source/Movie One.jpg", "Movie One", 2024, "movie", None, 27205, None, "tt0000001", "https://image.tmdb.org/t/p/original/x.jpg", True)},
            [],  # outranked_source_files
            {"total": 0, "by_media": {"movies": 0, "shows": 0, "collections": 0},
             "by_type": {"logo": 0, "background": 0, "squareart": 0}},  # artwork written this run
        ),
    )

    result = service.rename_posters(
        source_dirs=["/tmp/source"],
        destination_dir="/tmp/dest",
        dry_run=True,
    )

    assert result["success"] is True
    assert result["dry_run"] is True
    assert result["stats"]["total_assets"] == 1
    assert result["stats"]["total_media"] == 1
    assert result["stats"]["total_matched"] == 1
    assert result["stats"]["movies"] == 1


def test_filter_assets_for_target_prefers_matching_ids_and_title(test_db):
    service = AssetRenamerService(test_db)

    assets = [
        {
            "type": "movies",
            "title": "Movie One",
            "year": 2024,
            "normalized_title": "movieone2024",
            "tmdb_id": 101,
            "imdb_id": "tt0101",
            "files": ["/tmp/source/Movie One.jpg"],
        },
        {
            "type": "movies",
            "title": "Movie Two",
            "year": 2024,
            "normalized_title": "movietwo2024",
            "tmdb_id": 202,
            "imdb_id": "tt0202",
            "files": ["/tmp/source/Movie Two.jpg"],
        },
    ]

    filtered_assets, _filtered_index = service._filter_assets_for_target(
        assets,
        target_media_type="movie",
        target_title="Movie One",
        target_year=2024,
        target_tmdb_id=101,
        target_tvdb_id=None,
        target_imdb_id="tt0101",
        target_season_number=None,
    )

    assert len(filtered_assets) == 1
    assert filtered_assets[0]["title"] == "Movie One"


def test_filter_assets_for_target_respects_series_season_scope(test_db):
    service = AssetRenamerService(test_db)

    assets = [
        {
            "type": "shows",
            "title": "The Show",
            "year": 2023,
            "normalized_title": "theshow2023",
            "tvdb_id": 300,
            "season_numbers": [1, 2],
            "files": ["/tmp/source/The Show/Season01.jpg", "/tmp/source/The Show/Season02.jpg"],
        },
        {
            "type": "shows",
            "title": "Other Show",
            "year": 2023,
            "normalized_title": "othershow2023",
            "tvdb_id": 301,
            "season_numbers": [1],
            "files": ["/tmp/source/Other Show/Season01.jpg"],
        },
    ]

    filtered_assets, _filtered_index = service._filter_assets_for_target(
        assets,
        target_media_type="show",
        target_title="The Show",
        target_year=2023,
        target_tmdb_id=None,
        target_tvdb_id=300,
        target_imdb_id=None,
        target_season_number=2,
    )

    assert len(filtered_assets) == 1
    assert filtered_assets[0]["title"] == "The Show"


def test_artwork_stat_counts_files_written_not_matched_slots(test_db, tmp_path):
    """A re-run where everything is already in place must report 0 artwork placed — the stat
    used to sum resolved slots, so a no-op run claimed it had placed the whole library."""
    from util.data.construct import build_slots
    from util.data.normalization import normalize_titles

    art = tmp_path / "art"; _seed(art, ["logo.png", "square.jpg"])
    files = [str(art / "logo.png"), str(art / "square.jpg")]
    box = {
        "title": "Loki", "year": 2021, "tmdb_id": None, "tvdb_id": 84958, "imdb_id": None,
        "normalized_title": normalize_titles("Loki"), "type": None, "files": files,
        "slots": build_slots(logo=str(art / "logo.png"), square=str(art / "square.jpg")),
    }
    def _artwork_matched():
        return _matched(series=[{"title": "Loki", "year": 2021, "tvdb_id": 84958,
                                 "folder": "Loki (2021)", "files": files, "asset_ref": box}])

    svc = AssetRenamerService(test_db)
    dest = tmp_path / "dest"; dest.mkdir()

    *_, first_written = svc.rename_files(_artwork_matched(), str(dest), action_type="copy", asset_folders=True,
                                         dry_run=False)
    # Second run over the same destination: the files are already in place.
    *_, second_written = svc.rename_files(_artwork_matched(), str(dest), action_type="copy", asset_folders=True,
                                          dry_run=False)

    assert first_written["total"] == 2, "first run actually writes the logo + square"
    assert second_written["total"] == 0, "a no-op re-run must not report artwork as newly placed"

    # Broken down like the poster counts (by media type) plus by artwork type.
    assert first_written["by_media"] == {"movies": 0, "shows": 2, "collections": 0}
    assert first_written["by_type"] == {"logo": 1, "background": 0, "squareart": 1, "card": 0}


def _file_pick(root, name, **fields):
    """An on-disk poster plus the override row that pins it (relative to the drive root)."""
    from models.poster_override import PosterOverride

    path = root / name
    path.write_bytes(b"x")
    row = PosterOverride(media_type="show", tmdb_id=77, title="Show One", year=2020,
                         scope="slot", drive_id="cl-1", file=name, **fields)
    return str(path), row


def test_apply_poster_overrides_file_pick_swaps_exact_file(test_db, tmp_path):
    """A file pick drops that exact file into its slot even though no drive matched it to the
    show; the priority winner and the other drives' candidates all become runners. A season
    pick may fill a season no drive offered."""
    from services.asset_renamer import apply_poster_overrides

    box, matched, mm, cl = _override_fixture(test_db, tmp_path)
    poster_path, poster_row = _file_pick(tmp_path / "cl", "Unrelated Name (1999).jpg", season=None)
    season_path, season_row = _file_pick(tmp_path / "cl", "Whatever - Season 3.jpg", season=3)
    test_db.add_all([poster_row, season_row])
    test_db.commit()

    assert apply_poster_overrides(test_db, matched) == 2
    assert box["slots"]["poster"] == poster_path
    assert box["slot_runners"]["poster"] == [mm("Show One (2020).jpg"), cl("Show One (2020).jpg")]
    assert box["slots"]["seasons"][3] == season_path
    assert box["slots"]["seasons"][1] == mm("S1.jpg")  # untouched


def test_apply_poster_overrides_file_pick_missing_file_keeps_override(test_db, tmp_path):
    """A pick whose file vanished from the drive leaves the slot on normal priority and is
    kept (the file may come back on the next sync)."""
    from models.poster_override import PosterOverride
    from services.asset_renamer import apply_poster_overrides

    box, matched, mm, cl = _override_fixture(test_db, tmp_path)
    test_db.add(PosterOverride(media_type="show", tmdb_id=77, title="Show One", year=2020,
                               scope="slot", season=None, drive_id="cl-1", file="gone.jpg"))
    test_db.commit()

    assert apply_poster_overrides(test_db, matched) == 0
    assert box["slots"]["poster"] == mm("Show One (2020).jpg")
    assert test_db.query(PosterOverride).count() == 1


def test_apply_poster_overrides_file_pick_is_never_pruned(test_db, tmp_path):
    """Unlike a drive pin, a file pick that already wins by priority stays put."""
    from models.poster_override import PosterOverride
    from services.asset_renamer import apply_poster_overrides

    box, matched, mm, cl = _override_fixture(test_db, tmp_path)
    winner = tmp_path / "mm" / "Show One (2020).jpg"
    winner.write_bytes(b"x")
    test_db.add(PosterOverride(media_type="show", tmdb_id=77, title="Show One", year=2020,
                               scope="slot", season=None, drive_id="mm-1", file=winner.name))
    test_db.commit()

    assert apply_poster_overrides(test_db, matched) == 0
    assert box["slots"]["poster"] == str(winner)
    assert test_db.query(PosterOverride).count() == 1


def test_apply_poster_overrides_file_pick_fills_unmatched_item(test_db, tmp_path):
    """With the live media given, a pick for an item no drive matched synthesizes an entry so
    the file still places; a season the show lacks is skipped."""
    from models.poster_override import PosterOverride
    from services.asset_renamer import apply_poster_overrides

    _, matched, mm, cl = _override_fixture(test_db, tmp_path)
    matched["shows"] = []  # nothing matched Show One this run
    media = {"type": "shows", "title": "Show One", "year": 2020, "tmdb_id": 77,
             "folder": "/lib/Show One (2020)", "seasons": [{"season_number": 1}]}
    media_dict = {"collections": [], "movies": [], "shows": [media]}
    poster_path, poster_row = _file_pick(tmp_path / "cl", "Any Poster.jpg", season=None)
    s1_path, s1_row = _file_pick(tmp_path / "cl", "Any - Season 1.jpg", season=1)
    s2_path, s2_row = _file_pick(tmp_path / "cl", "Any - Season 2.jpg", season=2)
    test_db.add_all([poster_row, s1_row, s2_row])
    test_db.commit()

    assert apply_poster_overrides(test_db, matched, media_dict) == 2
    assert len(matched["shows"]) == 1
    entry = matched["shows"][0]
    assert entry["media_ref"] is media and entry["folder"] == media["folder"]
    assert entry["asset_ref"]["slots"]["poster"] == poster_path
    assert entry["asset_ref"]["slots"]["seasons"] == {1: s1_path}
    assert entry["files"] == [poster_path, s1_path]
    assert test_db.query(PosterOverride).count() == 3

    # Already matched items never get a second, synthesized entry.
    matched["shows"][0]["media_ref"] = media
    before = len(matched["shows"])
    apply_poster_overrides(test_db, matched, media_dict)
    assert len(matched["shows"]) == before


def test_apply_poster_overrides_domains_filter_keeps_posters_out_of_artwork_pass(test_db, tmp_path):
    from services.asset_renamer import apply_poster_overrides

    box, matched, mm, cl = _override_fixture(test_db, tmp_path)
    _, row = _file_pick(tmp_path / "cl", "Any Poster.jpg", season=None)
    test_db.add(row)
    test_db.commit()

    assert apply_poster_overrides(test_db, matched, domains=("artwork",)) == 0
    assert box["slots"]["poster"] == mm("Show One (2020).jpg")


def _artwork_pick(test_db, tmp_path, slot, name, **fields):
    """An artwork drive (seeded once), an on-disk file under it, and the artwork override row."""
    from models.artwork_drive import ArtworkDrive
    from models.poster_override import PosterOverride

    root = tmp_path / "art"
    if not test_db.query(ArtworkDrive).filter(ArtworkDrive.drive_id == "art-a").first():
        root.mkdir(exist_ok=True)
        test_db.add(ArtworkDrive(name="Art A", drive_id="art-a", subscribed=True, custom_path=str(root)))
        test_db.commit()
    path = root / name
    path.write_bytes(b"x")
    row = PosterOverride(media_type="show", tmdb_id=77, title="Show One", year=2020, domain="artwork",
                         scope="slot", slot=slot, drive_id="art-a", file=name, **fields)
    return str(path), row


def test_apply_artwork_file_pick_fills_a_piece_no_drive_offered(test_db, tmp_path):
    """An artwork file pick lands in its slot even when the matched box has no such piece,
    and the poster slots are untouched."""
    from services.asset_renamer import apply_poster_overrides

    box, matched, mm, cl = _override_fixture(test_db, tmp_path)
    logo_path, logo_row = _artwork_pick(test_db, tmp_path, "logo", "Any Logo.png")
    test_db.add(logo_row)
    test_db.commit()

    assert apply_poster_overrides(test_db, matched) == 1
    assert box["slots"]["logo"] == logo_path
    assert box["slots"]["poster"] == mm("Show One (2020).jpg")


def test_apply_artwork_file_pick_synthesizes_in_the_artwork_only_pass(test_db, tmp_path):
    """With the live media and artwork-only domains, an unmatched show gets an entry carrying
    just the picked pieces; a poster pick for the same show is left out of that pass."""
    from models.poster_override import PosterOverride
    from services.asset_renamer import apply_poster_overrides

    _, matched, mm, cl = _override_fixture(test_db, tmp_path)
    matched["shows"] = []
    media = {"type": "shows", "title": "Show One", "year": 2020, "tvdb_id": 5, "tmdb_id_ref": 77,
             "folder": "/lib/Show One (2020)", "seasons": [{"season_number": 1}]}
    media_dict = {"collections": [], "movies": [], "shows": [media]}
    bg_path, bg_row = _artwork_pick(test_db, tmp_path, "background", "Any Backdrop.jpg")
    sq_path, sq_row = _artwork_pick(test_db, tmp_path, "square", "Any Square.png")
    poster_path = tmp_path / "cl" / "Any Poster.jpg"
    poster_path.write_bytes(b"x")
    test_db.add_all([bg_row, sq_row, PosterOverride(
        media_type="show", tmdb_id=77, title="Show One", year=2020, scope="slot", drive_id="cl-1", file="Any Poster.jpg")])
    test_db.commit()

    assert apply_poster_overrides(test_db, matched, media_dict, domains=("artwork",)) == 2
    entry = matched["shows"][0]
    slots = entry["asset_ref"]["slots"]
    assert slots["background"] == bg_path and slots["square"] == sq_path
    assert slots["poster"] is None and slots["logo"] is None
    assert entry["files"] == [bg_path, sq_path]


def test_sourced_types_by_media_counts_artwork_file_picks(test_db, tmp_path):
    """Standalone cleanup sees a picked piece as sourced, so it never prunes what the rename places."""
    from services.artwork_scan import sourced_types_by_media

    logo_path, logo_row = _artwork_pick(test_db, tmp_path, "logo", "Any Logo.png")
    test_db.add(logo_row)
    test_db.commit()
    media = {"type": "shows", "title": "Show One", "year": 2020, "tmdb_id_ref": 77, "folder": "/lib/Show One (2020)"}

    sourced = sourced_types_by_media(test_db, {"collections": [], "movies": [], "shows": [media]}, boxes=[])
    assert sourced == {id(media): {"logo": {".png"}}}


def test_episode_cards_are_placed_under_their_episode_for_the_seasons_the_show_has(test_db, tmp_path):
    from util.data.construct import build_slots
    from util.data.normalization import normalize_titles

    art = tmp_path / "art"; _seed(art, ["a.jpg", "b.jpg", "c.jpg", "logo.png"])
    cards = {"S01E01": str(art / "a.jpg"), "S01E02": str(art / "b.jpg"), "S03E01": str(art / "c.jpg")}
    files = [*cards.values(), str(art / "logo.png")]
    box = {
        "title": "Loki", "year": 2021, "tmdb_id": None, "tvdb_id": 84958, "imdb_id": None,
        "normalized_title": normalize_titles("Loki"), "type": None, "files": files,
        "slots": build_slots(logo=str(art / "logo.png"), episodes=cards),
    }
    media = {"title": "Loki", "year": 2021, "seasons": [{"season_number": 1, "season_has_episodes": True}]}

    def matched():
        return _matched(series=[{"title": "Loki", "year": 2021, "tvdb_id": 84958, "folder": "Loki (2021)", "files": files,
                                 "asset_ref": box, "media_ref": media}])

    svc = AssetRenamerService(test_db)
    dest = tmp_path / "dest"; dest.mkdir()
    *_, written = svc.rename_files(matched(), str(dest), action_type="copy", asset_folders=True, dry_run=False)
    assert sorted(p.name for p in (dest / "Loki (2021)").iterdir()) == ["S01E01.jpg", "S01E02.jpg", "logo.png"]
    assert written["total"] == 3 and written["by_type"] == {"logo": 1, "background": 0, "squareart": 0, "card": 2}

    # The Include selection decides at placement: cards left out, the logo still goes.
    other = tmp_path / "other"; other.mkdir()
    *_, written = svc.rename_files(matched(), str(other), action_type="copy", asset_folders=True, dry_run=False, artwork_slot_filter={"logo"})
    assert [p.name for p in (other / "Loki (2021)").iterdir()] == ["logo.png"] and written["by_type"]["card"] == 0

    # Flat layout: the card carries its show's name.
    flat = tmp_path / "flat"; flat.mkdir()
    svc.rename_files(matched(), str(flat), action_type="copy", asset_folders=False, dry_run=False, artwork_slot_filter={"episodes"})
    assert sorted(p.name for p in flat.iterdir()) == ["Loki (2021)_S01E01.jpg", "Loki (2021)_S01E02.jpg"]


def test_a_movie_never_takes_episode_cards(test_db, tmp_path):
    from util.data.construct import build_slots
    from util.data.normalization import normalize_titles

    art = tmp_path / "art"; _seed(art, ["a.jpg"])
    box = {"title": "Loki", "year": 2021, "tmdb_id": 1, "tvdb_id": None, "imdb_id": None, "normalized_title": normalize_titles("Loki"),
           "type": None, "files": [str(art / "a.jpg")], "slots": build_slots(episodes={"S01E01": str(art / "a.jpg")})}
    svc = AssetRenamerService(test_db)
    dest = tmp_path / "dest"; dest.mkdir()
    svc.rename_files(_matched(movies=[{"title": "Loki", "year": 2021, "tmdb_id": 1, "folder": "Loki (2021)", "files": box["files"], "asset_ref": box}]),
                     str(dest), action_type="copy", asset_folders=True, dry_run=False)
    assert not list(dest.rglob("*.jpg"))


def test_a_pinned_card_takes_its_episode_whatever_the_drives_offer(test_db, tmp_path):
    from models.artwork_drive import ArtworkDrive
    from models.poster_override import PosterOverride
    from services.asset_renamer import apply_poster_overrides
    from util.data.construct import build_slots

    root = tmp_path / "art"
    (root / "cards").mkdir(parents=True)
    pinned = root / "cards" / "Other name - S01E02.jpg"
    pinned.write_bytes(b"x")
    test_db.add(ArtworkDrive(name="Art", drive_id="art", subscribed=True, custom_path=str(root)))
    test_db.add_all([
        PosterOverride(media_type="show", tmdb_id=9, title="Show One", year=2024, domain="artwork", scope="slot", slot="S01E02", drive_id="art", file="cards/Other name - S01E02.jpg"),
        PosterOverride(media_type="show", tmdb_id=9, title="Show One", year=2024, domain="artwork", scope="slot", slot="S07E01", drive_id="art", file="cards/Other name - S01E02.jpg"),
    ])
    test_db.commit()
    media = {"title": "Show One", "year": 2024, "tmdb_id": 9, "folder": "Show One (2024)", "seasons": [{"season_number": 1}]}
    box = {"slots": build_slots(episodes={"S01E01": "/elsewhere/a.jpg", "S01E02": "/elsewhere/b.jpg"}), "slot_runners": {}}
    matched = {"collections": [], "movies": [], "shows": [{"title": "Show One", "year": 2024, "tmdb_id": 9, "folder": "Show One (2024)",
                                                            "files": [], "asset_ref": box, "media_ref": media}]}

    assert apply_poster_overrides(test_db, matched) == 1                  # season 7 is not in the library: that pin waits
    assert box["slots"]["episodes"] == {"S01E01": "/elsewhere/a.jpg", "S01E02": str(pinned)}

    # A show nothing matched still gets its pinned card.
    lonely = {"title": "Show One", "year": 2024, "tmdb_id": 9, "folder": "Show One (2024)", "seasons": [{"season_number": 1}]}
    unmatched = {"collections": [], "movies": [], "shows": []}
    assert apply_poster_overrides(test_db, unmatched, {"movies": [], "shows": [lonely], "collections": []}) == 1
    assert unmatched["shows"][0]["asset_ref"]["slots"]["episodes"] == {"S01E02": str(pinned)}


# ── episode cards in Drive Usage ────────────────────────────────────────────


def test_merge_slots_keeps_the_cards_a_season_lost_as_runners():
    from util.posters.assets import merge_slots

    prio = {"/drives/A": 0, "/drives/B": 1}
    final = {"slots": {"poster": None, "seasons": {}, "episodes": {"S01E01": "/drives/A/c/1.jpg", "S01E02": "/drives/A/c/2.jpg"}}}
    lower = {"slots": {"poster": None, "seasons": {}, "episodes": {
        "S01E01": "/drives/B/c/1.jpg", "S01E03": "/drives/B/c/3.jpg", "S02E01": "/drives/B/c/21.jpg"}}}
    merge_slots(final, lower, prio)

    # Season 1 stays with A; B's season 1 cards are runners, the one A has no card for included.
    assert final["slots"]["episodes"] == {"S01E01": "/drives/A/c/1.jpg", "S01E02": "/drives/A/c/2.jpg", "S02E01": "/drives/B/c/21.jpg"}
    assert final["slot_runners"]["episodes"] == {"S01E01": ["/drives/B/c/1.jpg"], "S01E03": ["/drives/B/c/3.jpg"]}

    # A higher drive arriving later takes the season and the cards it displaces become runners.
    held = {"slots": {"poster": None, "seasons": {}, "episodes": {"S01E01": "/drives/B/c/1.jpg", "S01E02": "/drives/B/c/2.jpg"}}}
    merge_slots(held, {"slots": {"poster": None, "seasons": {}, "episodes": {"S01E01": "/drives/A/c/1.jpg"}}}, prio)
    assert held["slots"]["episodes"] == {"S01E01": "/drives/A/c/1.jpg"}
    assert held["slot_runners"]["episodes"] == {"S01E01": ["/drives/B/c/1.jpg"], "S01E02": ["/drives/B/c/2.jpg"]}

    # Runner lists already on a box ride through a later merge.
    target = {"slots": {"poster": "/p/x.jpg", "seasons": {}}}
    merge_slots(target, held, prio)
    assert target["slot_runners"]["episodes"] == held["slot_runners"]["episodes"]


def _two_card_drives(test_db, tmp_path):
    from models.artwork_drive import ArtworkDrive

    a_root = tmp_path / "art-a"; b_root = tmp_path / "art-b"
    a = _seed(a_root / "cards", ["Loki - S01E01.jpg"])
    b = _seed(b_root / "cards", ["Loki - S01E01.jpg", "Loki - S01E02.jpg"])
    test_db.add_all([
        ArtworkDrive(name="Art A", drive_id="art-a", subscribed=True, custom_path=str(a_root)),
        ArtworkDrive(name="Art B", drive_id="art-b", subscribed=True, custom_path=str(b_root)),
    ])
    test_db.commit()
    return a["Loki - S01E01.jpg"], b["Loki - S01E01.jpg"], b["Loki - S01E02.jpg"]


def test_drive_usage_lists_cards_by_episode_and_counts_the_ones_a_season_lost(test_db, tmp_path):
    from services.asset_renamer import build_artwork_drive_usage
    from util.data.construct import build_slots

    a1, b1, b2 = _two_card_drives(test_db, tmp_path)
    box = {"slots": build_slots(episodes={"S01E01": a1}), "slot_runners": {"episodes": {"S01E01": [b1], "S01E02": [b2]}}}
    media = {"title": "Loki", "year": 2021, "seasons": [{"season_number": 1}]}
    matched = _matched(series=[{"title": "Loki", "year": 2021, "tvdb_id": 84958, "folder": "Loki (2021)", "files": [a1],
                                "asset_ref": box, "media_ref": media}])
    dest = tmp_path / "dest"; dest.mkdir()

    *_, renamed = AssetRenamerService(test_db).rename_files(matched, str(dest), action_type="copy", asset_folders=True, dry_run=False)

    assert [p.name for p in (dest / "Loki (2021)").iterdir()] == ["S01E01.jpg"]
    result = build_artwork_drive_usage(test_db, renamed)
    usage = {u["drive_id"]: u for u in result["artwork_drive_usage"]}
    assert (usage["art-a"]["count"], usage["art-a"]["outranked"]) == (1, 0)
    assert (usage["art-b"]["count"], usage["art-b"]["outranked"]) == (0, 2)
    # A season's cards are one entry: the show's details once, then each episode's file name in its folder.
    [won] = result["artwork_drive_items"]["art-a"]
    assert (won["title"], won["type"], won["season"], won["folder"], won["cards"]) == ("Loki", "show", 1, os.path.dirname(a1), {"S01E01": "Loki - S01E01.jpg"})
    assert "slot" not in won and "file" not in won
    # The card A has no episode for is listed too, with the file B offers.
    [lost] = result["artwork_drive_outranked"]["art-b"]
    assert (lost["folder"], lost["cards"]) == (os.path.dirname(b1), {"S01E01": "Loki - S01E01.jpg", "S01E02": "Loki - S01E02.jpg"})


def test_pack_cards_keeps_a_big_card_library_a_small_report():
    from services.asset_renamer import pack_cards

    def item(title, slot, file, tmdb=1):
        return {"title": title, "year": 2021, "type": "show", "season": None, "slot": slot, "tmdb_id": tmdb, "tvdb_id": 84958, "imdb_id": "tt9140554",
                "poster_url": "https://image.tmdb.org/t/p/w342/abcdefghijklmnopqrstuvwxyz0.jpg", "available": True, "file": file}

    folder = "/config/artwork/gdrive/Some Maker/cards"
    logo = item("Loki", "logo", "/config/artwork/gdrive/Some Maker/logos/Loki (2021) {tmdb-1}.png")
    cards = [item("Loki", f"S{season:02d}E{episode:02d}", f"{folder}/Loki (2021) {{tmdb-1}} - S{season:02d}E{episode:02d}.jpg") for season in (1, 2) for episode in (1, 2, 3)]
    other = item("Dark", "S01E01", f"{folder}/Dark (2017) {{tmdb-2}} - S01E01.jpg", tmdb=2)
    packed = pack_cards([logo, *cards, other])
    # Anything but a card is untouched and stays where it was; cards go one entry per show and season.
    assert packed[0] is logo and [(p["title"], p["season"], sorted(p["cards"])) for p in packed[1:]] == [
        ("Loki", 1, ["S01E01", "S01E02", "S01E03"]), ("Loki", 2, ["S02E01", "S02E02", "S02E03"]), ("Dark", 1, ["S01E01"])]
    assert packed[1]["folder"] == folder and packed[1]["cards"]["S01E02"] == "Loki (2021) {tmdb-1} - S01E02.jpg"
    assert all("slot" not in p and "file" not in p for p in packed[1:]) and packed[1]["tmdb_id"] == 1 and packed[1]["available"] is True
    # Nothing is lost: every card's own item can be made again from its entry.
    again = [{**{k: v for k, v in p.items() if k not in ("folder", "cards")}, "season": None, "slot": slot, "file": f"{p['folder']}/{name}"}
             for p in packed[1:] for slot, name in p["cards"].items()]
    assert again == [*cards, other]
    # A show with 20 seasons of 24 cards: the packed list is a fraction of the size.
    many = [item("Long Runner", f"S{season:02d}E{episode:02d}", f"{folder}/Long Runner (2021) {{tmdb-1}} - S{season:02d}E{episode:02d}.jpg")
            for season in range(1, 21) for episode in range(1, 25)]
    assert len(json.dumps(pack_cards(many))) * 4 < len(json.dumps(many))


def test_drive_usage_leaves_cards_out_when_cards_are_not_placed(test_db, tmp_path):
    from services.asset_renamer import build_artwork_drive_usage
    from util.data.construct import build_slots

    a1, b1, b2 = _two_card_drives(test_db, tmp_path)
    box = {"slots": build_slots(episodes={"S01E01": a1}), "slot_runners": {"episodes": {"S01E01": [b1], "S01E02": [b2]}}}
    matched = _matched(series=[{"title": "Loki", "year": 2021, "folder": "Loki (2021)", "files": [a1], "asset_ref": box,
                                "media_ref": {"title": "Loki", "year": 2021, "seasons": [{"season_number": 1}]}}])
    dest = tmp_path / "dest"; dest.mkdir()

    *_, renamed = AssetRenamerService(test_db).rename_files(matched, str(dest), action_type="copy", asset_folders=True,
                                                            dry_run=False, artwork_slot_filter={"logo"})

    assert build_artwork_drive_usage(test_db, renamed)["artwork_drive_usage"] == []


def test_an_artwork_set_override_takes_the_drives_card_seasons(test_db, tmp_path):
    from models.poster_override import PosterOverride
    from services.asset_renamer import apply_poster_overrides
    from util.data.construct import build_slots

    a1, b1, b2 = _two_card_drives(test_db, tmp_path)
    a_other = str(tmp_path / "art-a" / "cards" / "Loki - S02E01.jpg")
    test_db.add(PosterOverride(media_type="show", tmdb_id=9, title="Loki", year=2021, domain="artwork", scope="set", drive_id="art-b"))
    test_db.commit()
    box = {"slots": build_slots(episodes={"S01E01": a1, "S02E01": a_other}),
           "slot_runners": {"episodes": {"S01E01": [b1], "S01E02": [b2]}}}
    matched = _matched(series=[{"title": "Loki", "year": 2021, "tmdb_id": 9, "folder": "Loki (2021)", "files": [],
                                "asset_ref": box, "media_ref": {"title": "Loki", "year": 2021, "seasons": [{"season_number": 1}]}}])

    assert apply_poster_overrides(test_db, matched) == 1

    # Season 1 is B's now, whole; season 2 stays where it was because B offers none.
    assert box["slots"]["episodes"] == {"S01E01": b1, "S01E02": b2, "S02E01": a_other}
    assert box["slot_runners"]["episodes"] == {"S01E01": [a1], "S01E02": []}
    assert test_db.query(PosterOverride).count() == 1

    # A second pass changes nothing: B already holds the season.
    assert apply_poster_overrides(test_db, matched) == 0
    assert box["slots"]["episodes"] == {"S01E01": b1, "S01E02": b2, "S02E01": a_other}


def test_a_pinned_card_leaves_the_card_it_replaced_as_a_runner(test_db, tmp_path):
    from models.poster_override import PosterOverride
    from services.asset_renamer import apply_poster_overrides
    from util.data.construct import build_slots

    a1, b1, _b2 = _two_card_drives(test_db, tmp_path)
    test_db.add(PosterOverride(media_type="show", tmdb_id=9, title="Loki", year=2021, domain="artwork", scope="slot",
                               slot="S01E01", drive_id="art-b", file="cards/Loki - S01E01.jpg"))
    test_db.commit()
    box = {"slots": build_slots(episodes={"S01E01": a1}), "slot_runners": {"episodes": {"S01E01": [b1]}}}
    matched = _matched(series=[{"title": "Loki", "year": 2021, "tmdb_id": 9, "folder": "Loki (2021)", "files": [],
                                "asset_ref": box, "media_ref": {"title": "Loki", "year": 2021, "seasons": [{"season_number": 1}]}}])

    assert apply_poster_overrides(test_db, matched) == 1
    assert box["slots"]["episodes"] == {"S01E01": b1}
    assert box["slot_runners"]["episodes"] == {"S01E01": [a1]}


def test_a_collection_is_looked_up_in_tmdbs_collection_search(test_db, monkeypatch):
    asked = []

    def fake_get(url, params=None, timeout=None):
        asked.append((url, params, timeout))
        return _FakeTmdbResponse({"results": [{"id": 404, "name": "John Wick Collection", "poster_path": "/jw.jpg"}]})

    monkeypatch.setattr("services.tmdb.requests.get", fake_get)
    found = AssetRenamerService(test_db)._search_tmdb_collection("John Wick", "fake-key")
    assert [collection["id"] for collection in found] == [404]
    assert asked == [("https://api.themoviedb.org/3/search/collection", {"api_key": "fake-key", "query": "John Wick", "include_adult": "false"}, 20)]


def test_a_collection_search_that_fails_says_so(test_db, monkeypatch):
    import requests

    failure = ""

    class Answer:
        def raise_for_status(self):
            if failure == "an error status":
                raise requests.HTTPError("500 Server Error")

        def json(self):
            raise ValueError("not JSON")

    def fake_get(url, params=None, timeout=None):
        if failure == "no answer":
            raise requests.ConnectionError("down")
        return Answer()

    monkeypatch.setattr("services.tmdb.requests.get", fake_get)
    _tmdb_waits(monkeypatch)
    from services import tmdb

    for failure in ("no answer", "an error status", "an unreadable answer"):
        with pytest.raises(tmdb.TmdbError):  # a failure is not "TMDB has no such collection"
            AssetRenamerService(test_db)._search_tmdb_collection("John Wick", "fake-key")
