import io

from PIL import Image

from services.overlays.base import ItemContext, normalize_placement
from services.overlays.config import normalize_config
from services.overlays.registry import get_type
from services.overlays.render import measure_badge, render_badge
from services.overlays.types import languages as lang_mod
from test_overlays import FakeClient, FakeMetadata, _engine, _sources, _state_items

GRAY = (90, 90, 90)


def _ctx(kind="movie", season=None, episode=None, **langs):
    ctx = ItemContext(media_type=kind, title="Item", year=2020, tmdb_id=1, tvdb_id=1, imdb_id=None, season_number=season, rel_path="srv|1",
                      episode_number=episode, episode=episode is not None)
    return ctx


def _file(audio=(), subtitle=()):
    return {"resolution": "1080", "path": "x.mkv", "audio_languages": list(audio), "subtitle_languages": list(subtitle)}


def _movie(audio=(), subtitle=()):
    ctx = _ctx()
    ctx.media = [_file(audio, subtitle)]
    return ctx


def _all_on(options):
    """The options with every language switched on (a new overlay starts with six)."""
    return {**options, "languages": {code: {**row, "enabled": True} for code, row in options["languages"].items()}}


def _name(path):
    return "/".join(path.rsplit("/", 2)[1:])


def _far(pixel, color, by=40):
    return max(abs(a - b) for a, b in zip(pixel, color)) > by


def test_languages_type_ships_kometas_languages_flags_and_box():
    ov = get_type("languages")
    desc = ov.describe()
    assert (desc["label"], desc["order"], desc["needs"], desc["targets"], desc["multi"]) == ("Languages", 62, ["media"], ["movie", "show", "season", "episode"], True)
    assert desc["canvases"] == ["poster", "card"] and desc["hidden_placement"] == []
    assert desc["hidden_placement_when"] == {"back_radius": {"style": ["square"]}}  # a square box has no corners to round
    p = desc["default_placement"]  # Kometa's box: translucent black, the flag against its edge, 190 wide
    assert (p["horizontal_align"], p["horizontal_offset"], p["vertical_align"], p["vertical_offset"]) == ("left", 35, "top", 35)
    assert (p["back_enabled"], p["back_style"], p["back_color"], p["back_padding"], p["back_radius"], p["back_min_width"], p["back_max_width"]) == (True, "solid", "#00000099", 0, 26, 190, 0)
    assert (p["font"], p["font_weight"], p["font_size"], p["letter_spacing"]) == ("Inter-Bold", "", 50, 0)  # Kometa's lettering, bundled

    opts = ov.default_options()
    assert {k: v for k, v in opts.items() if k != "languages"} == {
        "style": "round", "flag_height": 60, "source": "audio", "limit": 3, "code": "right", "lowercase": False, "layout": "stack",
        "episode_percent": 60, "apply_to_seasons": False}
    # Kometa's 85 languages with its weights and flags. The six it starts with are on, the rest are there to switch on.
    assert len(opts["languages"]) == 85 == len(lang_mod.LANGUAGES)
    assert [code for code, row in opts["languages"].items() if row["enabled"]] == ["en", "de", "fr", "es", "pt", "ja"] == list(lang_mod.START_ON)
    assert opts["languages"]["en"] == {"enabled": True, "text": "EN", "flag": "us", "priority": 610}
    assert opts["languages"]["ja"] == {"enabled": True, "text": "JA", "flag": "jp", "priority": 560}
    assert opts["languages"]["zh"] == {"enabled": False, "text": "ZH", "flag": "cn", "priority": 540}
    assert opts["languages"]["cy"]["flag"] == "gb" and opts["languages"]["fil"]["text"] == "FIL" and opts["languages"]["mos"]["priority"] == 1
    assert [d[3] for d in lang_mod.LANGUAGES] == sorted((d[3] for d in lang_mod.LANGUAGES), reverse=True)
    # Both flag sets hold a 102 x 60 file for every country, and every language's flag is one of them.
    assert len(lang_mod.COUNTRIES) == 203 and all(d[2] in lang_mod.COUNTRIES for d in lang_mod.LANGUAGES)
    for image_set in ("round", "square"):
        assert {path.stem for path in (lang_mod.IMAGES.bundled_dir / image_set).glob("*.png")} == set(lang_mod.COUNTRIES)
        with Image.open(lang_mod.IMAGES.path("jp", image_set)) as flag:
            assert flag.size == (102, 60)
    assert ov.image_items()[0] == ("af", "Afghanistan") and ("us", "United States") in ov.image_items() and len(ov.image_items()) == 203


def test_languages_schema_fits_the_page():
    ov = get_type("languages")
    fields = [f for f in ov.schema() if f["kind"] != "states"]
    assert [(f["key"], f["kind"], f.get("section"), f.get("canvas")) for f in fields] == [
        ("code", "select", "Flags", None), ("lowercase", "toggle", "Flags", None), ("style_height", "pair", "Flags", None),
        ("source_limit", "pair", "Flags", None), ("layout_share", "pair", "Flags", "poster"), ("layout", "select", "Flags", "card"),
        ("flags", "images", "Custom flags", None), ("apply_to_seasons", "toggle", "Seasons", "poster")]
    by_key = {f["key"]: f for f in fields}
    # The code's place leads the Text card and the lowercase switch takes its free cell.
    assert by_key["code"]["in_text_card"] is True and by_key["lowercase"]["in_text_card"] == "cell"
    assert [o["value"] for o in by_key["code"]["options"]] == ["right", "left", "none"]
    assert [[(p["kind"], p["key"]) for p in by_key[k]["pair"]] for k in ("style_height", "source_limit", "layout_share")] == [
        [("select", "style"), ("number", "flag_height")], [("select", "source"), ("number", "limit")], [("select", "layout"), ("number", "episode_percent")]]
    assert [o["value"] for o in by_key["style_height"]["pair"][0]["options"]] == ["round", "square", "half"]
    assert [o["value"] for o in by_key["source_limit"]["pair"][0]["options"]] == ["audio", "subtitle"]
    assert (by_key["source_limit"]["pair"][1]["min"], by_key["source_limit"]["pair"][1]["max"]) == (1, 10)
    # The uploader follows the style: Half draws the square flags.
    assert (by_key["flags"]["set_option"], by_key["flags"]["set_map"], by_key["flags"]["noun"]) == ("style", {"round": "round", "square": "square", "half": "square"}, "flag")
    # A card overlay has no share of episodes and no seasons.
    card = [f["key"] for f in ov.schema_for("card") if f["kind"] != "states"]
    assert card == ["code", "lowercase", "style_height", "source_limit", "layout", "flags"]
    table = next(f for f in ov.schema() if f["kind"] == "states")
    assert (table["key"], table["item_label"], table["split"], len(table["items"])) == ("languages", "Language", 2, 85)
    assert table["items"][0]["key"] == "en" and table["items"][0]["label"] == "English (en)"
    assert [(f["kind"], f["key"]) for f in table["items"][0]["fields"]] == [("text", "text"), ("select", "flag"), ("number", "priority")]
    # The column headings take the first row's help, so the other rows do not repeat it.
    assert all(f.get("help") for f in table["items"][0]["fields"]) and not any("help" in f for item in table["items"][1:] for f in item["fields"])
    assert all([f["key"] for f in item["fields"]] == ["text", "flag", "priority"] for item in table["items"])
    # The 203 countries are sent once for the table, not once per row.
    flag = table["items"][0]["fields"][1]
    assert flag["options_from"] == "countries" and "options" not in flag and table["items"][0]["fields"][0]["max"] == 8
    assert len(table["choices"]["countries"]) == 203 and table["choices"]["countries"][0] == {"value": "af", "label": "Afghanistan"}
    # The preview states: a badge of 1 to 10 languages, each shown while the limit allows it, the fullest first.
    variants = ov.variants(ov.default_options())
    assert [v["key"] for v in variants] == [str(n) for n in range(10, 0, -1)]
    assert variants[-1] == {"key": "1", "label": "1 language", "option": "limit", "labels": {str(n): "1 language" for n in range(1, 11)}}
    assert variants[7]["label"] == "3 languages" and sorted(variants[7]["labels"], key=int) == [str(n) for n in range(3, 11)]


def test_languages_badge_lists_what_the_media_has_by_priority():
    ov = get_type("languages")
    start = ov.default_options()
    # A new overlay draws the six languages it starts with and no other.
    assert [text for _p, text in ov.resolve(_movie(audio=["ko", "ja", "zh", "en"]), start, {}).cells] == ["EN", "JA"]
    assert ov.resolve(_movie(audio=["ko", "zh"]), start, {}) is None
    opts = _all_on(start)
    badge = ov.resolve(_movie(audio=["ja", "en"]), opts, {})
    assert [(_name(path), text) for path, text in badge.cells] == [("round/us.png", "EN"), ("round/jp.png", "JA")]  # English outranks Japanese
    assert (badge.key, badge.text, badge.image, badge.placement_overrides) == ("", "EN, JA", None, {})
    assert badge.cell_style == {"image_height": 60, "gap": 10, "spacing": 1, "across": False, "image_side": "left"}
    # No more than the limit, the highest priorities kept.
    many = _movie(audio=["zh", "ko", "ja", "fr", "en"])
    assert [text for _p, text in ov.resolve(many, opts, {}).cells] == ["EN", "FR", "JA"]
    assert [text for _p, text in ov.resolve(many, {**opts, "limit": 5}, {}).cells] == ["EN", "FR", "JA", "KO", "ZH"]
    assert [text for _p, text in ov.resolve(many, {**opts, "limit": 1}, {}).cells] == ["EN"]
    # A language switched off is never drawn, and a priority moves one up.
    rows = lambda **changes: {**opts, "languages": {**opts["languages"], **{code: {**opts["languages"][code], **change} for code, change in changes.items()}}}
    assert [text for _p, text in ov.resolve(many, rows(en={"enabled": False}), {}).cells] == ["FR", "JA", "KO"]
    assert [text for _p, text in ov.resolve(many, rows(zh={"priority": 999}), {}).cells] == ["ZH", "EN", "FR"]
    # Its own code and its own flag.
    own = ov.resolve(_movie(audio=["en", "pt"]), rows(en={"flag": "gb", "text": "ENG"}, pt={"flag": "br"}), {})
    assert [(_name(path), text) for path, text in own.cells] == [("round/gb.png", "ENG"), ("round/br.png", "PT")]
    # Subtitles are read instead when asked.
    both = _movie(audio=["ja"], subtitle=["en", "es"])
    assert [text for _p, text in ov.resolve(both, opts, {}).cells] == ["JA"]
    assert [text for _p, text in ov.resolve(both, {**opts, "source": "subtitle"}, {}).cells] == ["EN", "ES"]
    # A three-letter code, an older code and a code in capitals are the same language. One with no row draws nothing.
    assert [text for _p, text in ov.resolve(_movie(audio=["jpn", "ENG", "ger", "iw", "cmn"]), {**opts, "limit": 10}, {}).cells] == ["EN", "DE", "JA", "ZH", "HE"]
    assert lang_mod.language_of("fre") == "fr" and lang_mod.language_of("fil") == "fil" and lang_mod.language_of("und") == "" and lang_mod.language_of(None) == ""
    assert ov.resolve(_movie(audio=["und", "zxx"]), opts, {}) is None and ov.resolve(_movie(), opts, {}) is None
    none = _ctx()
    assert ov.resolve(none, opts, {}) is None  # the media was not read
    # A show has a language when enough of its episodes do. A season is badged only when asked, by its own episodes.
    show = _ctx("show")
    show.media = [_file(["ja", "en"]), _file(["ja", "en"]), _file(["ja"]), _file(["ja"]), _file(["ja"])]
    assert [text for _p, text in ov.resolve(show, opts, {}).cells] == ["JA"]  # English on 40 % of the episodes
    assert [text for _p, text in ov.resolve(show, {**opts, "episode_percent": 40}, {}).cells] == ["EN", "JA"]
    season = _ctx("show", season=1)
    season.media = show.media[:2]
    assert ov.resolve(season, opts, {}) is None
    assert [text for _p, text in ov.resolve(season, {**opts, "apply_to_seasons": True}, {}).cells] == ["EN", "JA"]
    episode = _ctx("show", season=1, episode=3)
    episode.media = [_file(["ja", "en"])]
    assert [text for _p, text in ov.resolve(episode, opts, {}).cells] == ["EN", "JA"]  # an episode is its own file


def test_languages_styles_and_options_shape_the_badge():
    ov = get_type("languages")
    opts = ov.default_options()
    movie = _movie(audio=["en", "ja"])
    round_ = ov.resolve(movie, opts, {})
    square = ov.resolve(movie, {**opts, "style": "square"}, {})
    half = ov.resolve(movie, {**opts, "style": "half"}, {})
    # Round: round flags, the Backdrop card's corners. Square: square flags, square corners. Half: square flags, round corners.
    assert [_name(p) for p, _t in round_.cells] == ["round/us.png", "round/jp.png"] and round_.placement_overrides == {}
    assert [_name(p) for p, _t in square.cells] == ["square/us.png", "square/jp.png"] and square.placement_overrides == {"back_radius": 0}
    assert [_name(p) for p, _t in half.cells] == ["square/us.png", "square/jp.png"] and half.placement_overrides == {}
    assert round_.signature != square.signature and round_.image_stamp != square.image_stamp and "+" in round_.image_stamp
    assert round_.signature.startswith("|EN, JA|||cells=us.png:EN+jp.png:JA@") and round_.signature.endswith("|across=False,gap=10,image_height=60,image_side=left,spacing=1")
    # The code at the left of the flag, in small letters, or not at all.
    left = ov.resolve(movie, {**opts, "code": "left", "lowercase": True}, {})
    assert left.cell_style["image_side"] == "right" and [t for _p, t in left.cells] == ["en", "ja"]
    hidden = ov.resolve(movie, {**opts, "code": "none"}, {})
    assert [t for _p, t in hidden.cells] == ["", ""] and hidden.placement_overrides == {"back_min_width": 0} and hidden.text == "EN, JA"
    assert ov.resolve(movie, {**opts, "code": "none", "style": "square"}, {}).placement_overrides == {"back_radius": 0, "back_min_width": 0}
    # Side by side, and a taller flag keeps its code in proportion.
    assert ov.resolve(movie, {**opts, "layout": "row"}, {}).cell_style["across"] is True
    assert ov.resolve(movie, {**opts, "flag_height": 90}, {}).cell_style == {"image_height": 90, "gap": 15, "spacing": 1, "across": False, "image_side": "left"}
    # Every change is a different badge.
    sigs = {ov.resolve(movie, o, {}).signature for o in (opts, {**opts, "style": "square"}, {**opts, "code": "left"}, {**opts, "code": "none"},
                                                          {**opts, "lowercase": True}, {**opts, "layout": "row"}, {**opts, "flag_height": 90})}
    assert len(sigs) == 7
    # The preview draws the highest priorities that are on, as many as the state says and the limit allows.
    assert [t for _p, t in ov.resolve_variant("3", opts).cells] == ["EN", "DE", "FR"] and [t for _p, t in ov.resolve_variant("1", opts).cells] == ["EN"]
    assert len(ov.resolve_variant("10", opts).cells) == 3 and len(ov.resolve_variant("", {**opts, "limit": 2}).cells) == 2
    assert len(ov.preview_badge("2", opts, "card").cells) == 2
    off = {**opts, "languages": {code: {**row, "enabled": False} for code, row in opts["languages"].items()}}
    assert ov.resolve_variant("3", off) is None and ov.resolve(movie, off, {}) is None


def test_languages_options_are_normalized():
    ov = get_type("languages")
    defaults = ov.default_options()
    assert ov.normalize_options(None) == defaults and ov.normalize_options({}) == defaults
    n = ov.normalize_options({"style": "neon", "source": "video", "code": "up", "layout": "grid", "flag_height": "9999", "limit": 0, "episode_percent": "x",
                              "lowercase": "true", "apply_to_seasons": "true", "extra": 1,
                              "languages": {"en": {"enabled": "false", "text": "  english-long  ", "flag": "GB", "priority": "5000"},
                                            "ja": {"flag": "atlantis", "text": ""}, "de": "junk", "xx": {"enabled": False}}})
    assert (n["style"], n["source"], n["code"], n["layout"], n["flag_height"], n["limit"], n["episode_percent"]) == ("round", "audio", "right", "stack", 300, 1, 60)
    assert n["lowercase"] is True and n["apply_to_seasons"] is True and "extra" not in n
    assert n["languages"]["en"] == {"enabled": False, "text": "english-", "flag": "gb", "priority": 1000}
    assert n["languages"]["ja"] == defaults["languages"]["ja"] and n["languages"]["de"] == defaults["languages"]["de"]  # an unknown flag and a blank code go back to the language's own
    assert "xx" not in n["languages"] and len(n["languages"]) == 85
    kept = ov.normalize_options({"style": "half", "source": "subtitle", "code": "none", "layout": "row", "flag_height": 45, "limit": 10})
    assert (kept["style"], kept["source"], kept["code"], kept["layout"], kept["flag_height"], kept["limit"]) == ("half", "subtitle", "none", "row", 45, 10)


def test_languages_badge_is_drawn_as_a_box_per_language():
    ov = get_type("languages")
    opts = ov.default_options()
    placement = normalize_placement({}, ov.default_placement())
    poster = Image.new("RGB", (1000, 1500), GRAY)
    three = ov.resolve_variant("3", opts)
    # Three boxes of 190 x 60, a pixel apart, from the top left corner the placement names.
    assert measure_badge(three, placement) == (35, 35, 190, 182)
    out, rect = render_badge(poster, three, placement)
    assert rect == (35, 35, 190, 182)
    box = lambda px: not _far(px, (36, 36, 36), 6)  # the gray under 60 % black
    for row in range(3):
        top = 35 + 61 * row
        assert _far(out.getpixel((35 + 50, top + 30)), GRAY) and not box(out.getpixel((35 + 50, top + 30)))  # the flag
        assert box(out.getpixel((35 + 184, top + 30)))                                                          # the box past the code
        assert max(out.getpixel((35 + 125, y))[0] for y in range(top + 12, top + 48)) > 230                     # white lettering beside the flag
        assert out.getpixel((35, top)) == GRAY and out.getpixel((35 + 189, top)) == GRAY                        # round corners at both ends
    assert not _far(out.getpixel((35 + 184, 35 + 60)), GRAY, 12) and out.getpixel((35 + 195, 35 + 30)) == GRAY  # the gap between two boxes, and nothing past them
    # Square: square flags in square boxes. Half: the flag's side square, the other side round.
    square, _r = render_badge(poster, ov.resolve_variant("3", {**opts, "style": "square"}), placement)
    assert _far(square.getpixel((35, 35)), GRAY) and box(square.getpixel((35 + 189, 35)))
    half, _r = render_badge(poster, ov.resolve_variant("3", {**opts, "style": "half"}), placement)
    assert _far(half.getpixel((35, 35)), GRAY) and half.getpixel((35 + 189, 35)) == GRAY
    # Side by side with the code at the left: the flag ends its box.
    row = ov.resolve_variant("2", {**opts, "layout": "row", "code": "left", "style": "square"})
    assert measure_badge(row, placement) == (35, 35, 381, 60)
    out, _r = render_badge(poster, row, placement)
    assert _far(out.getpixel((35 + 189 - 50, 65)), GRAY) and not box(out.getpixel((35 + 189 - 50, 65))) and box(out.getpixel((35 + 5, 65)))
    assert not _far(out.getpixel((35 + 190, 65)), GRAY, 12) and box(out.getpixel((35 + 191 + 5, 65)))  # the gap, then the next box
    # Flags alone fill their boxes, and anchor to the right like any badge.
    alone = ov.resolve_variant("3", {**opts, "code": "none"})
    assert measure_badge(alone, {**placement, "horizontal_align": "right"}) == (1000 - 35 - 102, 35, 102, 182)
    # A wider code widens every box of the badge alike. A cap on the width makes the lettering smaller instead.
    wide = ov.resolve(_movie(audio=["en", "mos"]), _all_on(opts), {})
    width = measure_badge(wide, placement)[2]
    assert width > 190 and measure_badge(wide, {**placement, "back_max_width": 200})[2] == 200
    # A code a little wider than EN gives up room after it and keeps the 190 box. A much wider one gets a wider box.
    one = lambda code, **pl: measure_badge(ov.resolve(_movie(audio=[code]), _all_on(opts), {}), {**placement, **pl})[2]
    assert one("en") == one("ko") == one("zh") == one("no") == 190 and 205 < one("wo") < 220
    assert one("it", back_min_width=0) < one("en", back_min_width=0) <= 190 < one("wo", back_min_width=0) == one("wo")  # no minimum: every box fits its own code
    # A taller flag makes a taller, wider box. With the backdrop off the badge is the flag and its code.
    tall = measure_badge(ov.resolve_variant("1", {**opts, "flag_height": 120}), placement)
    assert tall[3] == 120 and 305 < tall[2] < 320  # 204 for the flag, 20 each side of "EN"
    bare = measure_badge(ov.resolve_variant("1", opts), {**placement, "back_enabled": False})
    assert bare[3] == 60 and 170 < bare[2] < 190  # the flag, the gap and "EN", with no room after it
    off, _r = render_badge(poster, ov.resolve_variant("1", opts), {**placement, "back_enabled": False})
    assert off.getpixel((35 + bare[2] - 1, 35 + 2)) == GRAY and _far(off.getpixel((35 + 50, 65)), GRAY)
    # The other backdrops work per box too, and a 2000 px poster gets the same badge at twice the size.
    for style in ({"back_style": "gradient", "gradient_mode": "linear"}, {"back_style": "gradient", "gradient_mode": "center"}, {"back_line_width": 4}):
        _out, r = render_badge(poster, three, {**placement, **style})
        assert r == (35, 35, 190, 182), style
    banded, r = render_badge(poster, three, {**placement, "back_style": "band"})  # an edge band has no box: the flags and codes alone
    assert r[:2] == (35, 35) and r[2] < 190 and r[3] == 182 and banded.getpixel((500, 5))[0] < 60
    big, r = render_badge(Image.new("RGB", (2000, 3000), GRAY), three, placement)
    assert r == (35, 35, 190, 182) and _far(big.getpixel((170, 130)), GRAY) and big.getpixel((70, 70)) == GRAY


def test_engine_draws_audio_and_subtitle_flags_from_two_overlays(test_db, tmp_path):
    client = FakeClient()
    for lib in list(client.items.values()) + list(client.seasons.values()):
        for it in lib:
            it.client = client
    episodes = [_file(["ja"], ["en"]), _file(["ja"], ["en"]), _file(["ja", "en"], [])]
    client.media = {"10": [_file(["en", "ja"], ["eng", "spa"])], "20": episodes, "21": episodes}
    cfg = normalize_config({"enabled": True, "types": {"languages": {"enabled": True, "overlays": [
        {"name": "Audio", "options": {}},
        {"name": "Subtitles", "placement": {"horizontal_align": "right"}, "options": {"source": "subtitle", "style": "square"}},
    ]}}})
    assert [o["all_libraries"] for o in cfg["types"]["languages"]["overlays"]] == [True, True]  # both cover every library
    sources = _sources(tmp_path, 10, 20, 30)
    engine = _engine(test_db, client, FakeMetadata({}), cfg, sources=sources)
    assert engine._needs_tmdb is False
    stats = engine.run()
    engine.flush()
    assert client.media_calls == [("library", "1"), ("library", "2")]
    assert (stats["applied"], stats["no_badge"], stats["failed"]) == (2, 1, 0) and stats["by_state"] == {"AUDIO": 2, "SUBTITLES": 2}
    film = [line for line in _state_items(test_db)["srv|10"]["sig"].split("\n") if not line.startswith("cfg:")]
    assert [line.split("@")[0] for line in film] == ["languages:Audio|EN, JA|||cells=us.png:EN+jp.png:JA", "languages:Subtitles|EN, ES|||cells=us.png:EN+es.png:ES"]
    show = [line for line in _state_items(test_db)["srv|20"]["sig"].split("\n") if not line.startswith("cfg:")]
    assert [line.split("@")[0] for line in show] == ["languages:Audio|JA|||cells=jp.png:JA", "languages:Subtitles|EN|||cells=us.png:EN"]  # English audio on one episode in three
    with Image.open(io.BytesIO(dict(client.uploads)["10"])) as up:
        rgb = up.convert("RGB")
        assert _far(rgb.getpixel((85, 65)), GRAY) and _far(rgb.getpixel((1000 - 35 - 190 + 50, 65)), GRAY)  # a flag in each top corner
    # Nothing changed: nothing goes up again. A language added to the file is seen.
    again = _engine(test_db, client, FakeMetadata({}), cfg, sources=sources)
    assert again.run()["current"] == 2 and len(client.uploads) == 2
    client.media["10"] = [_file(["en", "ja", "fr"], ["eng", "spa"])]
    later = _engine(test_db, client, FakeMetadata({}), cfg, sources=sources)
    assert later.run()["refreshed"] == 1 and [i for i, _raw in client.uploads[2:]] == ["10"]


def test_languages_flags_can_be_listed_replaced_and_previewed(client, monkeypatch, tmp_path):
    from services.overlays import images

    monkeypatch.setattr(images, "config_overlays_dir", lambda: tmp_path / "overlays")
    ov = get_type("languages")
    listed = client.get("/api/overlays/images/languages").json()
    assert (listed["set"], listed["set_label"], listed["noun"], len(listed["images"])) == ("round", "Round", "flag", 203)
    assert listed["images"][0] == {"key": "af", "label": "Afghanistan", "source": "bundled", "custom": False}
    assert client.get("/api/overlays/images/languages", params={"set": "square"}).json()["set_label"] == "Square"
    assert client.get("/api/overlays/images/languages", params={"set": "half"}).status_code == 400  # Half draws the square set
    before = ov.resolve_variant("1", ov.default_options())
    buf = io.BytesIO()
    Image.new("RGB", (300, 200), (10, 200, 10)).save(buf, format="PNG")
    resp = client.post("/api/overlays/images/languages/us", params={"set": "round"}, files={"file": ("mine.png", buf.getvalue(), "image/png")})
    assert resp.status_code == 200 and resp.json()["custom"] is True
    custom = tmp_path / "overlays" / "languages" / "round" / "us.png"
    with Image.open(custom) as stored:
        assert stored.size == (102, 60)  # fitted onto the bundled flags' frame
    after = ov.resolve_variant("1", ov.default_options())
    assert after.cells[0][0] == str(custom) and after.signature != before.signature  # a replaced flag badges again
    assert ov.resolve_variant("1", {**ov.default_options(), "style": "half"}).cells[0][0].endswith("/assets/overlays/languages/square/us.png")
    assert client.delete("/api/overlays/images/languages/us", params={"set": "round"}).json()["custom"] is False and not custom.exists()
    # The preview draws the badge and says where it is.
    resp = client.post("/api/overlays/preview", json={"type": "languages", "variant": "2", "placement": {}, "options": {}})
    assert resp.status_code == 200 and resp.headers["x-overlay-rect"] == "35,35,190,121" and resp.headers["x-overlay-text"] == "EN, DE"
    card = client.post("/api/overlays/preview", json={"type": "languages", "variant": "1", "canvas": "card", "placement": {}, "options": {"layout": "row"}})
    assert card.status_code == 200 and card.headers["x-overlay-rect"] == "35,35,190,60"
    # Another Languages overlay is drawn under the one being edited, and can be dragged too.
    two = client.post("/api/overlays/preview", json={"type": "languages", "variant": "1", "placement": {}, "options": {},
                                                     "others": [{"type": "languages", "id": "languages:1", "variant": "10", "placement": {"horizontal_align": "right"}, "options": {"source": "subtitle"}}]})
    assert two.status_code == 200 and '"id":"languages:1","rect":[775,35,190,182]' in two.headers["x-overlay-layers"]


def test_a_languages_card_overlay_flags_each_episode_by_its_own_file(test_db, tmp_path):
    from test_overlays_cards import CardClient, _card, _config

    client = CardClient()
    client.media = {"201": [_file(["ja", "en"])], "202": [_file(["ja"])], "20": [_file(["ja", "en"]), _file(["ja"])]}
    engine = _engine(test_db, client, FakeMetadata({}), _config({"languages": [_card("languages")]}))
    engine.run()
    engine.flush()
    state = _state_items(test_db)
    assert state["srv|201"]["sig"].startswith("languages:Languages cards|EN, JA|||cells=us.png:EN+jp.png:JA@")
    assert state["srv|202"]["sig"].startswith("languages:Languages cards|JA|||cells=jp.png:JA@")
    assert "srv|203" not in state and "srv|20" not in state  # an episode with no file, and the show's poster, get nothing
