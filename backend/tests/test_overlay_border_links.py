"""Overlays linked to a holiday or a border rule: the border pass notes which posters got one,
and the engine draws the linked overlay on those posters in place of the type's normal one.
The pass also notes the shape of a border with rounded corners: an overlay's edge band stays
inside such a border and follows its corners."""

import io
import json
from pathlib import Path

from PIL import Image

from models.poster_border import PosterBorder
from models.setting import Setting
from services.border_replacer import BorderReplacerService, _render_bordered_image, rounded_band
from services.overlays.base import ItemContext, OverlayBadge, normalize_placement
from services.overlays.config import normalize_config, overlay_signature
from services.overlays.registry import get_type
from services.overlays.render import render_badges
from services.overlays.server import ServerOverlayEngine
from services.plex_border_rules import PlexBorderRule, PlexRuleMatcher, folder_match_keys
from services.poster_borders import NO_SHAPE, BorderNotes, border_choices, border_note, normalize_border_keys
from test_overlays import FakeClient, FakeMetadata, _engine, _sources, _state_items

ALWAYS = "range(01/01-12/31)"


def _poster(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (1000, 1500), (255, 255, 255)).save(path)


def _holiday(db, name="Winter", schedule=ALWAYS, colors=("#FF0000",)):
    row = db.query(Setting).filter(Setting.key == "border_replacer_holidays").first()
    value = json.dumps([{"name": name, "schedule": schedule, "colors": list(colors)}] if name else [])
    if row is None:
        db.add(Setting(key="border_replacer_holidays", value=value))
    else:
        row.value = value
    db.commit()


def _rule(name, folder, mode="include"):
    return PlexBorderRule(name=name, match="label", value="X", mode=mode, colors=["#00FF00"],
                          style_opts={"style": "solid"}, match_keys=folder_match_keys(folder))


def _notes(db) -> dict:
    return {Path(row.file_path).parent.name + "/" + Path(row.file_path).name: row.border for row in db.query(PosterBorder)}


def _run(db, tmp_path, **kwargs):
    args = {"border_colors": ["#0000FF"], "border_width": 26, "exclusion_list": [], "dry_run": False, "mode": "full", **kwargs}
    return BorderReplacerService(db).process_posters(source_dir=str(tmp_path / "tmp"), destination_dir=str(tmp_path / "dest"), **args)


# ── the border pass notes where each poster's border came from ───────────────

def test_border_pass_notes_holiday_and_rule_borders(test_db, tmp_path):
    for name in ("Elf (2003)/poster.png", "Elf (2003)/Season01.png", "Heat (1995)/poster.png", "Jaws (1975)/poster.png"):
        _poster(tmp_path / "tmp" / name)
    assert _run(test_db, tmp_path)["success"] is True
    assert _notes(test_db) == {}  # no holiday, no rule: nothing to note

    _holiday(test_db)
    matcher = PlexRuleMatcher([_rule("Classics", "Heat (1995)"), _rule("Hands off", "Jaws (1975)", mode="skip")])
    _run(test_db, tmp_path, season_mode="remove", plex_matcher=matcher)
    assert _notes(test_db) == {
        "Elf (2003)/poster.png": "holiday:Winter",
        "Heat (1995)/poster.png": "rule:Classics",   # a rule goes before the holiday
        "Jaws (1975)/poster.png": "rule:Hands off",  # left untouched by its rule
    }  # the season poster has its own border mode, so the holiday is not on it
    assert border_note(test_db, str(tmp_path / "dest" / "Elf (2003)" / "poster.png")) == ("holiday:Winter", NO_SHAPE)
    assert border_note(test_db, str(tmp_path / "dest" / "Elf (2003)" / "Season01.png")) == ("", NO_SHAPE)

    _run(test_db, tmp_path, plex_matcher=matcher)  # seasons follow the main border: the holiday is on them too
    assert _notes(test_db)["Elf (2003)/Season01.png"] == "holiday:Winter"

    _run(test_db, tmp_path, remove_borders=True, plex_matcher=None)  # Remove Borders: no holiday border is applied
    assert _notes(test_db) == {}


def test_border_pass_dry_run_and_gone_posters(test_db, tmp_path):
    _poster(tmp_path / "tmp" / "Elf (2003)" / "poster.png")
    _poster(tmp_path / "tmp" / "Heat (1995)" / "poster.png")
    _holiday(test_db)
    _run(test_db, tmp_path, dry_run=True)
    assert _notes(test_db) == {}
    _run(test_db, tmp_path)
    assert set(_notes(test_db)) == {"Elf (2003)/poster.png", "Heat (1995)/poster.png"}
    (tmp_path / "tmp" / "Heat (1995)" / "poster.png").unlink()
    _run(test_db, tmp_path)
    assert set(_notes(test_db)) == {"Elf (2003)/poster.png"}  # a poster no longer placed loses its note


def test_incremental_pass_notes_posters_it_leaves_as_they_are(test_db, tmp_path):
    """Posters bordered before the notes existed (or under a holiday or rule since renamed) get
    their note on the next pass, though nothing is processed again."""
    _poster(tmp_path / "tmp" / "Elf (2003)" / "poster.png")
    _poster(tmp_path / "tmp" / "Heat (1995)" / "poster.png")
    _holiday(test_db)
    rules = PlexRuleMatcher([_rule("Classics", "Heat (1995)")])
    assert _run(test_db, tmp_path, mode="incremental", plex_matcher=rules)["changed"] == 2
    expected = {"Elf (2003)/poster.png": "holiday:Winter", "Heat (1995)/poster.png": "rule:Classics"}
    assert _notes(test_db) == expected

    test_db.query(PosterBorder).delete()
    test_db.commit()
    assert _run(test_db, tmp_path, mode="incremental", plex_matcher=rules)["changed"] == 0
    assert _notes(test_db) == expected

    # A run without the rules cannot name the rule on a poster it leaves alone: its note stays.
    assert _run(test_db, tmp_path, mode="incremental", plex_matcher=None)["changed"] == 0
    assert _notes(test_db) == expected

    renamed = PlexRuleMatcher([_rule("Oldies", "Heat (1995)")])  # same style, new name: nothing to process, the note follows
    assert _run(test_db, tmp_path, mode="incremental", plex_matcher=renamed)["changed"] == 0
    assert _notes(test_db)["Heat (1995)/poster.png"] == "rule:Oldies"

    _holiday(test_db, name="")  # the holiday is over: every poster is bordered again and the note goes
    _run(test_db, tmp_path, mode="incremental", plex_matcher=renamed)
    assert _notes(test_db) == {"Heat (1995)/poster.png": "rule:Oldies"}


def test_border_notes_write_only_what_changed(test_db):
    notes = BorderNotes(test_db)
    notes.note("/dest/A/poster.jpg", "holiday:Winter")
    notes.note("/dest/B/poster.jpg", None)
    notes.save()
    assert {r.file_path: r.border for r in test_db.query(PosterBorder)} == {"/dest/A/poster.jpg": "holiday:Winter"}
    again = BorderNotes(test_db)
    again.note("/dest/A//poster.jpg", "rule:Gold")  # the same file, however its path is spelled
    again.note("/dest/C/poster.jpg", "holiday:Winter")
    again.save(placed=["/dest/A/poster.jpg", "/dest/C/poster.jpg"])
    assert {r.file_path: r.border for r in test_db.query(PosterBorder)} == {"/dest/A/poster.jpg": "rule:Gold", "/dest/C/poster.jpg": "holiday:Winter"}
    BorderNotes(test_db).save(placed=["/dest/C/poster.jpg"])
    assert [r.file_path for r in test_db.query(PosterBorder)] == ["/dest/C/poster.jpg"]


# ── the overlay settings ─────────────────────────────────────────────────────

def test_border_keys_are_cleaned():
    assert normalize_border_keys(["holiday: Winter ", "HOLIDAY:winter", "rule:4K", "theme:x", "rule:", 7, None]) == ["holiday:Winter", "rule:4K"]
    assert normalize_border_keys("holiday:Winter") == [] and normalize_border_keys(None) == []


def test_config_keeps_links_and_lets_a_linked_overlay_share_a_library():
    cfg = normalize_config({"enabled": True, "types": {"status": {"enabled": True, "overlays": [
        {"name": "Normal", "libraries": ["srv:2"]},
        {"name": "Winter", "libraries": ["srv:2"], "borders": ["holiday:Winter", "bogus"]},
        {"name": "Second", "libraries": ["srv:2"]},
    ]}}})
    overlays = cfg["types"]["status"]["overlays"]
    assert [o["borders"] for o in overlays] == [[], ["holiday:Winter"], []]
    assert [o["libraries"] for o in overlays] == [["srv:2"], ["srv:2"], []]  # only the overlays without a link share out the libraries
    assert overlay_signature(overlays[0]) == overlay_signature({**overlays[0], "borders": ["rule:X"]})  # a link draws nothing differently


def test_overlay_for_asks_the_linked_overlays_first():
    pick = ServerOverlayEngine._overlay_for
    tcfg = {"overlays": [
        {"name": "All", "all_libraries": True, "libraries": []},
        {"name": "TV", "all_libraries": False, "libraries": ["srv:2"]},
        {"name": "Winter", "all_libraries": True, "libraries": [], "borders": ["holiday:Winter", "rule:Gold"]},
        {"name": "Winter TV", "all_libraries": False, "libraries": ["srv:2"], "borders": ["holiday:Winter"]},
    ]}
    assert pick(tcfg, "srv:2")["name"] == "TV" and pick(tcfg, "srv:1")["name"] == "All"  # no holiday or rule border: never a linked one
    assert pick(tcfg, "srv:2", "holiday:Winter")["name"] == "Winter TV"
    assert pick(tcfg, "srv:1", "holiday:winter")["name"] == "Winter"  # a name's case does not matter
    assert pick(tcfg, "srv:2", "rule:Gold")["name"] == "Winter"       # linked goes before the library's own normal overlay
    assert pick(tcfg, "srv:2", "rule:Other")["name"] == "TV"          # a border no overlay is linked to: the normal one
    only_linked = {"overlays": [tcfg["overlays"][2]]}
    assert pick(only_linked, "srv:1") is None and pick(only_linked, "srv:1", "rule:Gold")["name"] == "Winter"
    off = {"overlays": [tcfg["overlays"][0], {**tcfg["overlays"][2], "enabled": False}]}
    assert pick(off, "srv:1", "holiday:Winter")["name"] == "All"


def test_custom_overlays_draw_a_linked_one_only_on_its_posters():
    custom = get_type("custom")
    tcfg = {"overlays": [
        {"name": "Everywhere", "all_libraries": True, "libraries": []},
        {"name": "Winter", "all_libraries": True, "libraries": [], "borders": ["holiday:Winter"]},
        {"name": "Winter TV", "all_libraries": False, "libraries": ["srv:2"], "borders": ["holiday:Winter"]},
    ]}
    names = lambda library, border="": [o["name"] for o in ServerOverlayEngine._overlays_for(custom, tcfg, library, border)]  # noqa: E731
    assert names("srv:1") == ["Everywhere"]
    assert names("srv:1", "holiday:Winter") == ["Everywhere", "Winter"]
    assert names("srv:2", "holiday:Winter") == ["Everywhere", "Winter", "Winter TV"]
    assert names("srv:2", "rule:Gold") == ["Everywhere"]


# ── the engine ───────────────────────────────────────────────────────────────

def _linked_config():
    return normalize_config({"enabled": True, "types": {"status": {"enabled": True, "overlays": [
        {"name": "Normal", "all_libraries": True},
        {"name": "Winter", "all_libraries": True, "borders": ["holiday:Winter"], "placement": {"vertical_offset": 400}, "options": {"states": {"ended": {"text": "DONE"}}}},
    ]}}})


def _note(db, path, border):
    notes = BorderNotes(db)
    notes.note(path, border)
    notes.save()


def test_engine_draws_the_linked_overlay_on_posters_with_that_border(test_db, tmp_path):
    client = FakeClient()
    sources = _sources(tmp_path, 20, 30)
    meta = FakeMetadata({1: {"status": "Ended", "first_air_date": "2010-01-01"}, 2: {"status": "Ended", "first_air_date": "2010-01-01"}})
    _note(test_db, sources[("srv", "30")], "holiday:Winter")
    engine = _engine(test_db, client, meta, _linked_config(), sources=sources)
    assert engine.run()["applied"] == 2
    engine.flush()
    items = _state_items(test_db)
    assert "status:ended|DONE|" in items["srv|30"]["sig"] and "status:ended|ENDED|" in items["srv|20"]["sig"]
    ctx = engine._context("srv", client.items["2"][1], None, client, sources[("srv", "30")])
    assert ctx.border == "holiday:Winter" and engine._resolve(ctx)[0][0][2]["vertical_offset"] == 400

    # The holiday is over: the border pass clears the note and the normal overlay comes back.
    _note(test_db, sources[("srv", "30")], None)
    second = _engine(test_db, client, meta, _linked_config(), sources=sources)
    stats = second.run()
    second.flush()
    assert stats["refreshed"] == 1 and stats["current"] == 1
    assert "status:ended|ENDED|" in _state_items(test_db)["srv|30"]["sig"]


def test_upload_hook_and_stale_check_follow_the_posters_border(test_db, tmp_path):
    client = FakeClient()
    sources = _sources(tmp_path, 30)
    path = sources[("srv", "30")]
    meta = FakeMetadata({2: {"status": "Ended", "first_air_date": "2010-01-01"}})
    show = client.items["2"][1]
    engine = _engine(test_db, client, meta, _linked_config(), sources=sources)
    composite = engine.compose_for_upload("srv", show, path)
    client.upload_image(show, "poster", composite)
    engine.record_upload("srv", show, True)
    assert "status:ended|ENDED|" in _state_items(test_db)["srv|30"]["sig"]
    assert _engine(test_db, client, meta, _linked_config(), sources=sources).badge_stale("srv", show, path) is False

    # The poster now carries the holiday's border: the badge on the server is the wrong overlay's.
    _note(test_db, path, "holiday:Winter")
    fresh = _engine(test_db, client, meta, _linked_config(), sources=sources)
    assert fresh.badge_stale("srv", show, path) is True
    composite = fresh.compose_for_upload("srv", show, path)
    client.upload_image(show, "poster", composite)
    fresh.record_upload("srv", show, True)
    assert "status:ended|DONE|" in _state_items(test_db)["srv|30"]["sig"]


def test_engine_reads_no_notes_while_no_overlay_is_linked(test_db, tmp_path, monkeypatch):
    import services.overlays.server as server_mod

    client = FakeClient()
    sources = _sources(tmp_path, 30)
    _note(test_db, sources[("srv", "30")], "holiday:Winter")
    asked = []
    monkeypatch.setattr(server_mod, "border_note", lambda db, path: asked.append(path) or ("holiday:Winter", NO_SHAPE))
    plain = normalize_config({"enabled": True, "types": {"status": {"enabled": True, "overlays": [{"name": "Normal"}]}}})
    engine = _engine(test_db, client, FakeMetadata({}), plain, sources=sources)
    assert engine._context("srv", client.items["2"][1], None, client, sources[("srv", "30")]).border == "" and asked == []
    linked = _engine(test_db, client, FakeMetadata({}), _linked_config(), sources=sources)
    assert linked._context("srv", client.items["2"][1], None, client, sources[("srv", "30")]).border == "holiday:Winter"
    assert linked._context("srv", client.items["2"][1], None, client).border == ""  # badged on the server's own poster: no file, no note
    assert ItemContext.from_server_item(client.items["2"][1], "srv").border == ""


# ── the page's API ───────────────────────────────────────────────────────────

def test_config_lists_the_holidays_and_rules_to_link(client, test_db):
    assert client.get("/api/overlays/config").json()["borders"] == []
    _holiday(test_db, name="Winter", schedule="range(12/01-12/31)")
    test_db.add(Setting(key="border_replacer_plex_rules", value=json.dumps([
        {"name": "Classics", "match": "label", "value": "Old", "mode": "include", "colors": ["#FFFFFF"]},
        {"name": "", "match": "genre", "value": "Horror", "mode": "skip"},
    ])))
    test_db.commit()
    assert client.get("/api/overlays/config").json()["borders"] == border_choices(test_db) == [
        {"key": "holiday:Winter", "kind": "holiday", "name": "Winter", "detail": "12/01 to 12/31"},
        {"key": "rule:Classics", "kind": "rule", "name": "Classics", "detail": "label Old"},
        {"key": "rule:genre:Horror", "kind": "rule", "name": "genre:Horror", "detail": "genre Horror"},  # a rule without a name goes by what it matches
    ]
    body = {"enabled": True, "types": {"status": {"enabled": True, "overlays": [{"name": "Winter", "borders": ["holiday:Winter"]}]}}}
    saved = client.post("/api/overlays/config", json=body).json()["config"]
    assert saved["types"]["status"]["overlays"][0]["borders"] == ["holiday:Winter"]


def test_preview_draws_the_linked_holidays_or_rules_border(client, test_db, monkeypatch):
    import api.poster_manager as pm

    monkeypatch.setattr(pm, "_load_preview_base", lambda _db: Image.new("RGB", (1000, 1500), (90, 90, 90)))
    _holiday(test_db, name="Winter", schedule="range(01/01-01/01)" if _today_is_not_new_years_day() else "range(07/01-07/01)", colors=("#FF0000",))
    test_db.add(Setting(key="border_replacer_plex_rules", value=json.dumps([
        {"name": "Classics", "match": "label", "value": "Old", "mode": "include", "colors": ["#00FF00"]},
    ])))
    test_db.commit()

    def corner(border: str):
        resp = client.post("/api/overlays/preview", json={"type": "status", "variant": "ended", "base": "bordered", "border": border})
        assert resp.status_code == 200
        with Image.open(io.BytesIO(resp.content)) as img:
            return img.convert("RGB").getpixel((0, 0))

    near = lambda got, want: all(abs(a - b) <= 3 for a, b in zip(got, want))  # noqa: E731
    assert corner("") == (90, 90, 90)  # the holiday is not on today and no main border is set
    assert near(corner("holiday:Winter"), (255, 0, 0))
    assert near(corner("rule:Classics"), (0, 255, 0))
    assert corner("holiday:Gone") == (90, 90, 90)  # a holiday that was removed: the saved settings as they are


def _today_is_not_new_years_day() -> bool:
    from core.app_timezone import now_in_app_tz

    now = now_in_app_tz()
    return (now.month, now.day) != (1, 1)


def test_a_poster_written_without_the_border_pass_loses_its_note(test_db):
    from services.poster_borders import forget_borders

    _note(test_db, "/dest/A/poster.jpg", "holiday:Winter")
    _note(test_db, "/dest/B/poster.jpg", "rule:Hands off")
    forget_borders(test_db, ["/dest/A//poster.jpg", "/dest/C/poster.jpg"])
    assert {r.file_path: r.border for r in test_db.query(PosterBorder)} == {"/dest/B/poster.jpg": "rule:Hands off"}
    forget_borders(test_db, [])
    assert test_db.query(PosterBorder).count() == 1


def test_webhook_promotion_drops_the_note_of_a_poster_it_replaces(test_db, tmp_path, monkeypatch):
    """With the border pass off a webhook copies the poster it staged over the placed one: plain again."""
    import modules.upload as upload_module
    from models.drive import Drive
    from models.job import Job

    dest = tmp_path / "dest"

    class _Renamer:
        def __init__(self, _db, **_kwargs):
            pass

        def rename_posters(self, **_kwargs):
            staged = dest / "tmp" / "Elf (2003)" / "poster.jpg"
            staged.write_bytes(b"new")
            return {"success": True, "renamed_files": [str(staged)], "stats": {"total_matched": 1, "movies": 1, "series": 0, "collections": 0}}

    monkeypatch.setattr("modules.upload.PosterRenameService", _Renamer)
    for folder in ("Elf (2003)", "Heat (1995)"):
        (dest / "tmp" / folder).mkdir(parents=True)
        (dest / "tmp" / folder / "poster.jpg").write_bytes(b"staged")
        (dest / folder).mkdir()
        (dest / folder / "poster.jpg").write_bytes(b"bordered")
    _note(test_db, str(dest / "Elf (2003)" / "poster.jpg"), "holiday:Winter")
    _note(test_db, str(dest / "Heat (1995)" / "poster.jpg"), "holiday:Winter")
    test_db.add(Setting(key="poster_destination", value=str(dest)))
    test_db.add(Setting(key="poster_drive_priority", value=json.dumps({"drive_ids": [1]})))
    test_db.add(Setting(key="plex_webhook_adopt_existing_processed", value="false"))
    test_db.add(Drive(id=1, name="Drive", drive_id="drive-1", style_type="MM2K", subscribed=True))
    job = Job(job_type="Plex Upload Webhook", status="pending", progress=0, message="Queued")
    test_db.add(job)
    test_db.commit()

    upload_module._run_webhook_preupload_rename_pass(test_db, job, {"media_type": "movie", "title": "Elf", "year": 2003, "tmdb_id": 1, "imdb_id": None, "tvdb_id": None, "season_number": None})
    assert (dest / "Elf (2003)" / "poster.jpg").read_bytes() == b"new"
    assert (dest / "Heat (1995)" / "poster.jpg").read_bytes() == b"bordered"
    assert _notes(test_db) == {"Heat (1995)/poster.jpg": "holiday:Winter"}  # left alone by the copy: its note stays


# ── a rounded border's shape, for an overlay's edge band ─────────────────────

ROUNDED = {"style": "solid", "corner_radius": 80}
FLUSH = {"back_enabled": True, "back_style": "band", "gradient_start": "#000000FF", "gradient_band_height": 1500}  # from the poster's very edge, as the band starts out
INSIDE = {**FLUSH, "gradient_band_offset": 26, "gradient_band_left": 26, "gradient_band_right": 26}  # set in by the border's width
WHITE, GREY = (255, 255, 255), (128, 128, 128)


def _shapes(db) -> dict:
    return {Path(row.file_path).parent.name + "/" + Path(row.file_path).name: (row.band_width, row.inner_radius) for row in db.query(PosterBorder)}


def _dark(pixel) -> bool:
    """Under the band near its solid end (black, a few rows into a long fade)."""
    return max(pixel) < 40


def _rounded_poster() -> Image.Image:
    """A grey poster in a white 26 px border with rounded corners, as the border pass draws it."""
    return _render_bordered_image(Image.new("RGB", (1000, 1500), GREY), 26, WHITE, ROUNDED)


def test_rounded_band_is_the_shape_the_border_is_drawn_with(tmp_path):
    assert rounded_band(ROUNDED, 26) == (26, 54)
    assert rounded_band({"style": "gradient", "gradient_colors": ["#FF0000", "#0000FF"], "corner_radius": 80, "remove_existing": True}, 30) == (30, 50)
    assert rounded_band({"style": "solid"}, 26) == rounded_band(None, 26) == rounded_band({"style": "solid", "corner_radius": 26}, 26) == NO_SHAPE
    assert rounded_band({"style": "remove", "corner_radius": 80}, 26) == NO_SHAPE
    frame = tmp_path / "frame.png"
    Image.new("RGBA", (1000, 1500)).save(frame)
    assert rounded_band({"style": "image", "overlay_path": str(frame), "corner_radius": 80}, 26) == NO_SHAPE  # a frame image brings its own corners
    assert rounded_band({"style": "image", "overlay_path": str(tmp_path / "gone.png"), "corner_radius": 80}, 26) == (26, 54)  # no frame file: a solid band is drawn
    poster = _rounded_poster()
    assert poster.getpixel((30, 30)) == WHITE and poster.getpixel((26 + 54, 26 + 54)) == GREY  # the corner fill, and the art past the arc


def test_notes_keep_a_rounded_borders_shape(test_db):
    notes = BorderNotes(test_db)
    notes.note("/dest/A/poster.jpg", None, (26, 54))
    notes.note("/dest/B/poster.jpg", "holiday:Winter", (40, 50))
    notes.note("/dest/C/poster.jpg", None, (26, 0))  # square corners: nothing to keep
    notes.save()
    assert _shapes(test_db) == {"A/poster.jpg": (26, 54), "B/poster.jpg": (40, 50)}
    assert border_note(test_db, "/dest/A//poster.jpg") == ("", (26, 54))
    assert border_note(test_db, "/dest/B/poster.jpg") == ("holiday:Winter", (40, 50))
    assert border_note(test_db, "/dest/C/poster.jpg") == border_note(test_db, None) == ("", NO_SHAPE)
    again = BorderNotes(test_db)
    again.note("/dest/A/poster.jpg", None, (26, 34))  # the rounding was changed
    again.note("/dest/B/poster.jpg", "holiday:Winter")  # the holiday's border is square now
    again.save()
    assert _shapes(test_db) == {"A/poster.jpg": (26, 34), "B/poster.jpg": (0, 0)}
    last = BorderNotes(test_db)
    last.note("/dest/A/poster.jpg", None)
    last.save()
    assert _shapes(test_db) == {"B/poster.jpg": (0, 0)}


def test_border_pass_notes_the_shape_of_rounded_borders(test_db, tmp_path):
    for name in ("Elf (2003)/poster.png", "Elf (2003)/Season01.png", "Elf (2003)/S01E01.png", "Heat (1995)/poster.png", "Jaws (1975)/poster.png"):
        _poster(tmp_path / "tmp" / name)
    classics = PlexBorderRule(name="Classics", match="label", value="X", mode="include", colors=["#00FF00"],
                              style_opts={"style": "solid", "corner_radius": 90, "band_width": 40}, match_keys=folder_match_keys("Heat (1995)"))
    matcher = PlexRuleMatcher([classics, _rule("Hands off", "Jaws (1975)", mode="skip")])
    assert _run(test_db, tmp_path, style_opts=ROUNDED, plex_matcher=matcher)["success"] is True
    assert _shapes(test_db) == {
        "Elf (2003)/poster.png": (26, 54),
        "Elf (2003)/Season01.png": (26, 54),  # seasons follow the main border
        "Heat (1995)/poster.png": (40, 50),   # its rule's own width and rounding
        "Jaws (1975)/poster.png": (0, 0),     # left untouched by its rule: noted for the rule alone
    }  # an episode's card gets no border
    for name, (width, radius), color in (("Elf (2003)/poster.png", (26, 54), (0, 0, 255)), ("Heat (1995)/poster.png", (40, 50), (0, 255, 0))):
        with Image.open(tmp_path / "dest" / name) as img:  # the noted shape is the drawn one
            placed = img.convert("RGB")
        assert placed.getpixel((width + 3, width + 3)) == color and placed.getpixel((width + radius, width + radius)) == WHITE

    _run(test_db, tmp_path, style_opts=ROUNDED, season_mode="custom", season_border_colors=["#FF0000"], season_border_width=30,
         season_style_opts={"style": "solid", "corner_radius": 60}, plex_matcher=matcher)
    assert _shapes(test_db)["Elf (2003)/Season01.png"] == (30, 30)  # the seasons' own style
    _run(test_db, tmp_path, style_opts=ROUNDED, season_mode="remove", plex_matcher=matcher)
    assert "Elf (2003)/Season01.png" not in _shapes(test_db)
    _run(test_db, tmp_path, style_opts={"style": "solid"}, plex_matcher=None)  # square corners again
    assert _shapes(test_db) == {}


def test_incremental_pass_notes_the_shape_of_posters_it_leaves_as_they_are(test_db, tmp_path):
    """Posters rounded before the shape was noted get it on the next pass, though nothing is processed again."""
    _poster(tmp_path / "tmp" / "Elf (2003)" / "poster.png")
    _poster(tmp_path / "tmp" / "Elf (2003)" / "S01E01.png")
    assert _run(test_db, tmp_path, mode="incremental", style_opts=ROUNDED)["success"] is True
    assert _shapes(test_db) == {"Elf (2003)/poster.png": (26, 54)}
    test_db.query(PosterBorder).delete()
    test_db.commit()
    assert _run(test_db, tmp_path, mode="incremental", style_opts=ROUNDED)["changed"] == 0
    assert _shapes(test_db) == {"Elf (2003)/poster.png": (26, 54)}  # the card is still left out


def test_band_stays_inside_a_rounded_border_and_follows_its_corners():
    poster, shape, badge = _rounded_poster(), rounded_band(ROUNDED, 26), OverlayBadge(key="x", text="X")
    flush = normalize_placement(FLUSH)
    square, _rects = render_badges(poster, [(badge, flush)])
    out, _rects = render_badges(poster, [(badge, flush)], border=shape)
    for spot in ((500, 5), (5, 100), (994, 100), (30, 30), (969, 30)):  # the top strip, the sides, the two corner fills
        assert _dark(square.getpixel(spot))   # without the shape the band lies over the border too
        assert out.getpixel(spot) == WHITE    # with it the border is left alone
    assert _dark(out.getpixel((500, 30))) and _dark(out.getpixel((80, 80)))  # the art is under the band, up to the arc
    for strip in ((0, 0, 1000, 26), (0, 0, 26, 1500), (974, 0, 1000, 1500), (0, 1474, 1000, 1500)):
        assert out.crop(strip).tobytes() == poster.crop(strip).tobytes()
    # On the art, away from the corner squares, the band is what it was (this long one reaches the bottom corners too).
    assert out.crop((80, 26, 920, 1474)).tobytes() == square.crop((80, 26, 920, 1474)).tobytes()
    assert out.crop((26, 80, 974, 1420)).tobytes() == square.crop((26, 80, 974, 1420)).tobytes()

    # Wherever the band is set, it ends at the border: part way into it, at its inner edge, or further in.
    for inset, corner in ((10, (30, 30)), (26, (30, 30)), (30, (31, 31))):
        placement = normalize_placement({**FLUSH, "gradient_band_offset": inset, "gradient_band_left": inset, "gradient_band_right": inset})
        cut = render_badges(poster, [(badge, placement)], border=shape)[0]
        assert cut.getpixel(corner) == WHITE and cut.getpixel((500, 20)) == WHITE and _dark(cut.getpixel((500, 40)))
        assert _dark(render_badges(poster, [(badge, placement)])[0].getpixel(corner))

    small = poster.resize((500, 750))  # a poster uploaded smaller: the shape scales with it
    assert render_badges(small, [(badge, flush)], border=shape)[0].getpixel((15, 15)) == WHITE
    assert _dark(render_badges(small, [(badge, flush)])[0].getpixel((15, 15)))

    upward = {**flush, "gradient_band_edge": "bottom"}  # the mirrored band meets the bottom corners the same way
    mirrored = render_badges(poster, [(badge, upward)], border=shape)[0]
    assert mirrored.getpixel((30, 1469)) == WHITE and mirrored.getpixel((500, 1495)) == WHITE and _dark(mirrored.getpixel((500, 1469)))
    assert _dark(render_badges(poster, [(badge, upward)])[0].getpixel((30, 1469)))


def _band_config(**band):
    return normalize_config({"enabled": True, "types": {"status": {"enabled": True, "overlays": [
        {"name": "Banded", "all_libraries": True, "placement": {**FLUSH, **band}},
    ]}}})


def _note_shape(db, path, shape):
    notes = BorderNotes(db)
    notes.note(path, None, shape)
    notes.save()


def _corner(raw: bytes):
    with Image.open(io.BytesIO(raw)) as img:
        return img.convert("RGB").getpixel((30, 30))


def test_engine_keeps_the_band_inside_a_posters_rounded_border(test_db, tmp_path):
    buf = io.BytesIO()
    _rounded_poster().save(buf, format="PNG")
    client = FakeClient()
    sources = _sources(tmp_path, 30, raw=buf.getvalue())
    path, show = sources[("srv", "30")], client.items["2"][1]
    meta = FakeMetadata({2: {"status": "Ended", "first_air_date": "2010-01-01"}})
    run = lambda: _engine(test_db, client, meta, _band_config(), sources=sources)  # noqa: E731

    first = run()
    assert first.run()["applied"] == 1
    first.flush()
    assert "cfg:border" not in _state_items(test_db)["srv|30"]["sig"] and max(_corner(client.uploads[-1][1])) < 60  # no shape noted yet: the band lies over the border

    # The next border pass notes the shape of the poster it leaves as it is: the badge is redone on the same file.
    _note_shape(test_db, path, (26, 54))
    assert run().badge_stale("srv", show, path) is True
    second = run()
    assert second.run()["refreshed"] == 1
    second.flush()
    assert _state_items(test_db)["srv|30"]["sig"].endswith("\ncfg:border:26:54") and min(_corner(client.uploads[-1][1])) > 240
    assert run().run()["current"] == 1 and run().badge_stale("srv", show, path) is False

    uploads = len(client.uploads)
    composite = run().compose_for_upload("srv", show, path)  # the uploader's own push is drawn the same way
    assert min(_corner(Path(composite).read_bytes())) > 240 and len(client.uploads) == uploads


def test_engine_reads_the_shape_only_for_a_poster_under_an_edge_band(test_db, tmp_path):
    client = FakeClient()
    sources = _sources(tmp_path, 20, 30)
    _note_shape(test_db, sources[("srv", "30")], (26, 54))  # the other show's poster has square corners: no note
    meta = FakeMetadata({1: {"status": "Ended", "first_air_date": "2010-01-01"}, 2: {"status": "Ended", "first_air_date": "2010-01-01"}})
    square, rounded = client.items["2"]

    def badged(show, **band):
        engine = _engine(test_db, client, meta, _band_config(**band), sources=sources)
        ctx = engine._context("srv", show, None, client, sources[("srv", show.item_id)])
        return ctx.rounded_border, "cfg:border" in engine._signature(ctx, engine._resolve(ctx)[0])

    assert badged(rounded) == badged(rounded, **INSIDE) == ((26, 54), True)
    assert badged(square) == (NO_SHAPE, False)
    for band in ({"back_style": "solid"}, {"back_enabled": False}):  # no band: no note is read, and the poster is badged as before
        assert badged(rounded, **band) == (NO_SHAPE, False)
    banded = _engine(test_db, client, meta, _band_config(), sources=sources)
    assert banded._context("srv", rounded, None, client).rounded_border == NO_SHAPE  # badged on the server's own poster: no file, no note


def test_preview_keeps_the_band_inside_the_saved_rounded_border(client, test_db, monkeypatch):
    import api.poster_manager as pm

    monkeypatch.setattr(pm, "_load_preview_base", lambda _db: Image.new("RGB", (1000, 1500), GREY))
    test_db.add(Setting(key="border_replacer_colors", value=json.dumps(["#FFFFFF"])))
    test_db.add(Setting(key="border_replacer_corner_radius", value="80"))
    test_db.commit()

    def shot(base: str, placement: dict) -> Image.Image:
        resp = client.post("/api/overlays/preview", json={"type": "status", "variant": "ended", "base": base, "placement": placement})
        assert resp.status_code == 200
        with Image.open(io.BytesIO(resp.content)) as img:
            return img.convert("RGB")

    for placement in (FLUSH, INSIDE):
        bordered = shot("bordered", placement)
        assert bordered.getpixel((30, 30)) == bordered.getpixel((500, 5)) == WHITE and _dark(bordered.getpixel((500, 40)))
    assert _dark(shot("plain", FLUSH).getpixel((30, 30)))  # no border on the sample: the band runs to the edge


def test_a_holidays_own_rounded_border_is_the_shape_noted(test_db, tmp_path):
    _poster(tmp_path / "tmp" / "Elf (2003)" / "poster.png")
    test_db.add(Setting(key="border_replacer_holidays", value=json.dumps([
        {"name": "Winter", "schedule": ALWAYS, "colors": ["#FF0000"], "style": {"style": "solid", "corner_radius": 90, "band_width": 40}},
    ])))
    test_db.commit()
    assert _run(test_db, tmp_path, style_opts={"style": "solid"})["success"] is True  # the main border has square corners
    assert _notes(test_db) == {"Elf (2003)/poster.png": "holiday:Winter"} and _shapes(test_db) == {"Elf (2003)/poster.png": (40, 50)}
    with Image.open(tmp_path / "dest" / "Elf (2003)" / "poster.png") as img:
        placed = img.convert("RGB")
    assert placed.getpixel((43, 43)) == (255, 0, 0) and placed.getpixel((90, 90)) == WHITE  # drawn as noted
