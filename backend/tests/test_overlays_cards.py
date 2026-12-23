"""Episode cards: card overlays (an overlay that badges 16:9 episode cards instead of posters),
the episode listings of both servers, the cards' Plex upload folders and the Tools' card kind."""

import hashlib
import io
import json
import time
import zipfile
from dataclasses import replace
from datetime import timedelta
from xml.etree.ElementTree import Element

import pytest
from PIL import Image

from models.overlay import OverlayItem
from modules.tools import TOOLS
from services.overlays import sharing, text_vars
from services.overlays.base import (CANVAS_CARD, CANVAS_POSTER, TEXT_FIT, TEXT_FIT_ALT, TEXT_FIT_END, TEXT_GAP, TEXT_GAP_BREAK, ItemContext, OverlayBadge, cjk_face,
                                    normalize_placement)
from services.overlays.config import normalize_config
from services.overlays.metadata import NAMES_RETRY_SECONDS, MetadataProvider, stand_in_name
from services.overlays.registry import all_types, get_type
from services.overlays.render import _badge_geometry, measure_badge, render_badge, render_badges
from services.overlays.rules import Unavailable
from services.overlays.types.episode_info import _short, _two_rows, original_languages
from services.overlays.server import ServerOverlayEngine
from services.plex_bundles import plex_bundle_dir, plex_uploads_dir, prune_plex_uploads, save_plex_metadata_paths
from services.poster_tools import IMAGE_KINDS, RESET_DEFAULT_KINDS, PosterTools, kind_applies, server_kind
from test_media_server_jellyfin import make_client as make_jellyfin
from test_media_server_plex import FakeSection, _video, make_client as make_plex
from test_overlays import INSTANCE, LIBRARIES, TODAY, FakeClient, FakeMetadata, _engine, _item, _Resp, _sources, _state_items, count_from_today
from util.media_server.jellyfin import JellyfinClient
from util.media_server.plex import PlexClient, bundle_identity
from util.media_server.types import IMAGE_KIND_CARD, IMAGE_KIND_POSTER, MediaServerItem


@pytest.fixture(autouse=True)
def one_today(monkeypatch):
    count_from_today(monkeypatch)


@pytest.fixture
def isolated_overlay_files(tmp_path):
    return tmp_path


def _card_bytes(size=(1920, 1080), color=(60, 90, 120)):
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="JPEG", quality=95)
    return buf.getvalue()


def _episode(item_id, season, number, *, show="20", title=None, ratings=None, thumb="/thumb/e", released=None, guid=None, library="2"):
    return MediaServerItem(item_id=str(item_id), item_type="episode", title=title or f"Episode {number}", library_key=f"srv:{library}", index=number,
                           season_index=season, show_id=show, parent_title="Live", thumb_path=thumb, ratings=dict(ratings or {}), release_date=released, guid=guid)


class CardClient(FakeClient):
    """FakeClient plus the show library's episodes, each with a card of the server's own."""

    def __init__(self):
        super().__init__()
        self.episodes = {"2": [_episode(201, 1, 1, ratings={"audience": 8.2}), _episode(202, 1, 2, ratings={"audience": 5.0}), _episode(203, 0, 1)]}
        self.own = {e.item_id: {f"metadata://card/{e.item_id}": _card_bytes()} for e in self.episodes["2"]}
        self.episode_listings = 0

    def get_library_episodes(self, library_key):
        self.episode_listings += 1
        return [self._current(e) for e in self.episodes.get(str(library_key).split(":")[-1], [])]

    def find_episode(self, show, season_index, index):
        return next((e for e in self.episodes["2"] if e.show_id == show.item_id and (e.season_index, e.index) == (season_index, index)), None)

    def get_item(self, item_id):
        return next((self._current(e) for e in self.episodes["2"] if e.item_id == str(item_id)), None) or super().get_item(item_id)

    def reset_image(self, item, kind):
        self.resets.append((item.item_id, kind))
        return True


def _card(key, name=None, **over):
    otype = get_type(key)
    return {"name": name or f"{otype.label} cards", "canvas": "card", "all_libraries": True, "placement": otype.card_placement(), "options": otype.default_options(), **over}


def _config(types, **top):
    """Card overlays with "Badge episodes with no Posterflow card" on, which most of these tests are about."""
    return normalize_config({"enabled": True, "badge_server_cards": True, **top,
                             "types": {key: {"enabled": True, "overlays": overlays} for key, overlays in types.items()}})


def _ctx(season=2, episode=5, **kw):
    base = dict(media_type="show", title="Live", year=2020, tmdb_id=1, tvdb_id=1, imdb_id=None, season_number=season, rel_path="srv|201",
                episode_number=episode, episode_title="The One", owner_id="20", library_key="2")
    return ItemContext(**{**base, **kw})


def _shown(badge):
    """The badge's text with the parts that may shrink to fit the card marked: the name in [ ],
    the name in a second language in { }."""
    out, close = [], "]"
    for ch in badge.text:
        if ch in (TEXT_FIT, TEXT_FIT_ALT):
            close = "]" if ch == TEXT_FIT else "}"
            out.append("[" if ch == TEXT_FIT else "{")
        else:
            out.append(close if ch == TEXT_FIT_END else ch)
    return "".join(out)


# ── types and settings ───────────────────────────────────────────────────────

def test_a_type_says_what_its_overlays_can_badge():
    canvases = {key: otype.canvases() for key, otype in all_types().items()}
    assert canvases["resolution"] == canvases["audio"] == canvases["rating"] == canvases["custom"] == (CANVAS_POSTER, CANVAS_CARD)
    assert canvases["episode_info"] == (CANVAS_CARD,)
    assert canvases["status"] == canvases["edition"] == canvases["streaming"] == canvases["content_rating"] == canvases["mediastinger"] == (CANVAS_POSTER,)
    for key, otype in all_types().items():
        desc = otype.describe()
        assert desc["canvases"] == list(canvases[key])
        assert (desc["card_schema"] is not None) == (desc["card_placement"] is not None) == (CANVAS_CARD in canvases[key]), key


def test_a_card_overlay_has_its_own_fields():
    keys = lambda fields: [f["key"] for f in fields]  # noqa: E731
    rating, resolution, custom = (get_type(key).describe() for key in ("rating", "resolution", "custom"))
    # No season switch, no share of episodes and no TMDB on a card: an episode is judged by itself.
    assert "apply_to_seasons" in keys(rating["schema"]) and "fallback_tmdb" in keys(rating["schema"])
    assert not {"apply_to_seasons", "fallback_tmdb"} & set(keys(rating["card_schema"]))
    assert not {"apply_to_seasons", "episode_percent"} & set(keys(resolution["card_schema"])) and "episode_percent" in keys(resolution["schema"])
    assert not {"apply_to_seasons", "posters"} & set(keys(custom["card_schema"]))
    source = lambda fields: [o["value"] for f in fields if f["key"] == "source" for o in f["options"]]  # noqa: E731
    assert "tmdb" in source(rating["schema"]) and source(rating["card_schema"]) == ["server_audience", "server_critic", "server_user"]
    # Every key is there once per canvas, and no field names the other canvas's space.
    for desc in (rating, resolution, custom):
        for fields in (desc["schema"], desc["card_schema"]):
            assert len(keys(fields)) == len(set(keys(fields)))
            assert not any("canvas" in f and f["canvas"] not in (CANVAS_POSTER, CANVAS_CARD) for f in fields)
        assert "1000x1500 poster" not in json.dumps(desc["card_schema"]) and "1920x1080 card" not in json.dumps(desc["schema"])
    assert "1920x1080 card" in json.dumps(resolution["card_schema"]) and "<<episode_number" in json.dumps(custom["card_schema"])


def test_settings_keep_an_overlays_canvas():
    cfg = _config({
        "rating": [{"name": "Posters", "libraries": ["srv:2"]}, {"name": "Cards", "canvas": "card", "libraries": ["srv:2"], "borders": ["holiday:Xmas"]},
                   {"name": "More cards", "canvas": "card", "libraries": ["srv:2", "srv:3"]}],
        "status": [{"name": "Status", "canvas": "card"}],           # a type that only badges posters
        "episode_info": [{"name": "Numbers"}],                       # a type that only badges cards
    })
    posters, cards, more = cfg["types"]["rating"]["overlays"]
    # A library is named by one overlay of a type and canvas: the poster overlay and the first card overlay both keep it.
    assert (posters["canvas"], posters["libraries"]) == ("poster", ["srv:2"]) and (cards["canvas"], cards["libraries"]) == ("card", ["srv:2"])
    assert more["libraries"] == ["srv:3"] and cards["borders"] == []  # a card has no border to be linked to
    assert cfg["types"]["status"]["overlays"][0]["canvas"] == "poster" and cfg["types"]["episode_info"]["overlays"][0]["canvas"] == "card"
    # A card overlay is kept inside a server's cropped view until it says no; a poster overlay has nothing to say.
    assert (cards["keep_in_crop"], more["keep_in_crop"]) == (True, True) and "keep_in_crop" not in posters
    left = _config({"rating": [{"name": "Cards", "canvas": "card", "keep_in_crop": False}, {"name": "Posters", "keep_in_crop": False}]})
    assert left["types"]["rating"]["overlays"][0]["keep_in_crop"] is False and "keep_in_crop" not in left["types"]["rating"]["overlays"][1]
    # A card's placement starts from the type's card placement, and reaches across the card's width.
    assert cards["placement"]["horizontal_align"] == "left" and posters["placement"]["horizontal_align"] == "right"
    wide = {"horizontal_offset": 1700, "back_min_width": 1500}
    assert normalize_placement(wide, canvas=CANVAS_CARD)["horizontal_offset"] == 1700 and normalize_placement(wide)["horizontal_offset"] == 1000
    assert normalize_placement(wide, canvas=CANVAS_CARD)["back_min_width"] == 1500 and normalize_placement(wide)["back_min_width"] == 1000


def test_a_card_overlay_travels_as_a_card_overlay():
    cfg = _config({"rating": [_card("rating", "Scores")], "episode_info": [_card("episode_info", "Numbers", keep_in_crop=False)]})
    data, names = sharing.build_export(cfg, [("rating", 0), ("episode_info", 0)])
    assert names == ["Scores", "Numbers"]
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        assert [e["canvas"] for e in json.loads(zf.read(sharing.MANIFEST))["overlays"]] == ["card", "card"]
    with sharing.open_import(io.BytesIO(data)) as found:
        taken = found.take([0, 1])["overlays"]
    assert [(t["type"], t["overlay"]["canvas"], t["overlay"]["enabled"]) for t in taken] == [("rating", "card", False), ("episode_info", "card", False)]
    assert taken[0]["overlay"]["placement"]["horizontal_align"] == "left"
    assert [t["overlay"]["keep_in_crop"] for t in taken] == [True, False]   # whether it is kept inside a server's crop travels with it


# ── an episode's context and what the types make of it ───────────────────────

def test_an_episode_takes_its_ids_from_its_show_and_its_facts_from_itself():
    show = _item(20, "show", "Live", 2020, tmdb=1, tvdb=7, library="2", ratings={"audience": 9.9}, content_rating="TV-MA")
    episode = _episode(201, 2, 5, title="The One", ratings={"audience": 7.1}, released="2024-03-02")
    ctx = ItemContext.from_server_item(episode, "srv", show)
    assert (ctx.media_type, ctx.title, ctx.year, ctx.tmdb_id, ctx.tvdb_id, ctx.owner_id) == ("show", "Live", 2020, 1, 7, "20")
    assert (ctx.season_number, ctx.episode_number, ctx.episode_title, ctx.rel_path) == (2, 5, "The One", "srv|201")
    assert (ctx.ratings, ctx.release_date, ctx.content_rating, ctx.library_id) == ({"audience": 7.1}, "2024-03-02", "TV-MA", "srv:2")
    assert ctx.is_episode and not ctx.is_season and (ctx.target, ctx.canvas, ctx.by_episodes) == ("episode", "card", False)
    assert ServerOverlayEngine._label(ctx) == "Live (2020) · S02E05"
    # Without its show at hand (a restore by id) it still names the show.
    assert ItemContext.from_server_item(episode, "srv").title == "Live"
    season = ItemContext.from_server_item(_item(21, "season", "Season 2", None, parent="20", index=2, library="2"), "srv", show)
    assert season.is_season and not season.is_episode and (season.target, season.canvas, season.by_episodes) == ("season", "poster", True)


def test_resolution_and_audio_judge_an_episode_by_its_own_file():
    res, audio = get_type("resolution"), get_type("audio")
    file = {"resolution": "4k", "hdr": True, "dovi": True, "path": "/tv/Live S02E05.mkv", "audio_titles": ["English (TrueHD Atmos 7.1)"]}
    other = {"resolution": "1080", "hdr": False, "dovi": False, "path": "/tv/Live S02E05 - web.mkv", "audio_titles": ["English (AAC Stereo)"]}
    # With two versions of the episode any one of them counts, as for a movie: no share of episodes.
    ctx = _ctx(media=[other, file])
    assert res.resolve(ctx, res.default_options(), {}).key == "4kdv" and audio.resolve(ctx, audio.default_options(), {}).key == "truehd_atmos"
    assert res.resolve(_ctx(media=[]), res.default_options(), {}) is None


def test_rating_on_a_card_is_the_servers_score_for_the_episode():
    rating = get_type("rating")
    opts = rating.default_options()
    assert rating.card_needs(opts) == () and rating.needs_for(opts) == ("tmdb",)
    show_tmdb = {"tmdb": {"vote_average": 9.1, "vote_count": 500}}
    assert rating.resolve(_ctx(ratings={"audience": 7.4}), opts, show_tmdb).text == "7.4"
    assert rating.resolve(_ctx(), opts, show_tmdb) is None                     # TMDB's score is the show's, never an episode's
    assert rating.resolve(_ctx(), {**opts, "source": "tmdb"}, show_tmdb) is None
    assert rating.resolve(_ctx(season=None, episode=None), opts, show_tmdb).text == "9.1"  # the show's poster still falls back to it


def test_episode_info_writes_the_number_the_way_it_is_picked():
    info = get_type("episode_info")
    opts = info.default_options()
    assert info.resolve(_ctx(), opts, {}).text == "S02E05" and info.resolve_variant("", opts).text == "S02E05"
    assert info.resolve(_ctx(season=0, episode=3), opts, {}).text == "S00E03"
    assert info.resolve(_ctx(season=0, episode=3), {**opts, "specials": False}, {}) is None
    assert info.resolve(_ctx(season=None, episode=None), opts, {}) is None       # a show's poster: nothing to number
    written = {key: info.resolve(_ctx(), {**opts, "number": key}, {}) for key in ("s0e0", "0x00", "words", "episode", "e00", "none")}
    assert {key: badge.text for key, badge in written.items() if badge} == {
        "s0e0": "S2E5", "0x00": "2x05", "words": "Season 2 · Episode 5", "episode": "Episode 5", "e00": "E05",
    } and written["none"] is None                                                # no number and no name: nothing to draw
    # The picker shows each choice as the preview draws it.
    labels = [o["label"] for o in next(f for f in info.schema() if f["key"] == "number")["options"]]
    plain = ["S02E05", "S2E5", "2x05", "Season 2 · Episode 5", "Episode 5", "E05"]
    assert labels == [*plain, *(f"{number} + air date" for number in plain), "Air date", "No number"]
    assert info.needs_for(opts) == ()


def test_episode_info_writes_the_air_date_beside_the_number_or_in_its_place():
    info = get_type("episode_info")
    opts = info.default_options()
    aired = _ctx(release_date="2024-07-05T00:00:00.0000000Z")                   # a server's date may carry a time
    # In the number's place, written the way it is picked.
    styles = [o["value"] for o in next(f for f in info.schema() if f["key"] == "date_style")["options"]]
    written = {style: info.resolve(aired, {**opts, "number": "date", "date_style": style}, {}).text for style in styles}
    assert written == {
        "mdy": "Jul 5, 2024", "dmy": "5 Jul 2024",
        "mdy_slash": "07/05/2024", "dmy_slash": "05/07/2024", "mdy_dash": "07-05-2024", "dmy_dash": "05-07-2024", "iso": "2024-07-05",
        # Each style in numbers again, with no leading zeros.
        "mdy_slash_short": "7/5/2024", "dmy_slash_short": "5/7/2024", "mdy_dash_short": "7-5-2024", "dmy_dash_short": "5-7-2024", "iso_short": "2024-7-5",
    }
    # Beside the number, with a separator of its own.
    assert info.resolve(aired, {**opts, "number": "s00e00_date"}, {}).text == "S02E05 · Jul 5, 2024"
    assert info.resolve(aired, {**opts, "number": "words_date", "date_separator": "dash", "date_style": "dmy"}, {}).text == "Season 2 · Episode 5 - 5 Jul 2024"
    # The name joins it like it joins a number.
    named = {**opts, "number": "s00e00_date", "name": "after", "separator": "bar"}
    assert _shown(info.resolve(aired, named, {})) == "S02E05 · Jul 5, 2024 | [The One]"
    assert _shown(info.resolve(aired, {**named, "name": "below"}, {})) == "S02E05 · Jul 5, 2024\n[The One]"
    assert _shown(info.resolve(aired, {**named, "number": "date", "name": "above"}, {})) == "[The One]\nJul 5, 2024"
    # No air date on the server: the number goes alone, and a date by itself leaves nothing but the name.
    assert info.resolve(_ctx(), {**opts, "number": "s00e00_date"}, {}).text == "S02E05"
    assert info.resolve(_ctx(release_date="soon"), {**opts, "number": "date"}, {}) is None
    assert _shown(info.resolve(_ctx(), {**opts, "number": "date", "name": "after"}, {})) == "[The One]"
    # The preview and the pickers show the sample date.
    assert info.resolve_variant("", {**opts, "number": "date"}).text == "Jul 19, 2024"
    assert info.resolve_variant("", {**opts, "number": "e00_date", "date_style": "iso"}).text == "E05 · 2024-07-19"
    fields = {f["key"]: f for f in info.schema()}
    assert [o["label"] for o in fields["date_style"]["options"]] == [
        "Jul 19, 2024", "19 Jul 2024", "07/19/2024", "7/19/2024", "19/07/2024", "19/7/2024", "07-19-2024", "7-19-2024", "19-07-2024", "19-7-2024",
        "2024-07-19", "2024-7-19",
    ]
    assert "date" in fields["date_style"]["show_when"]["number"] and "s00e00_date" in fields["date_style"]["show_when"]["number"]
    assert "date" not in fields["date_separator"]["show_when"]["number"] and "s00e00" not in fields["date_style"]["show_when"]["number"]
    assert "date" in fields["separator"]["show_when"]["number"] and "none" not in fields["separator"]["show_when"]["number"]
    assert info.needs_for({**opts, "number": "s00e00_date"}) == ()


def test_episode_info_writes_the_badge_in_capitals_when_asked():
    info = get_type("episode_info")
    opts = {**info.default_options(), "capitals": True, "number": "words_date", "name": "below", "name_gap": 20}
    aired = _ctx(release_date="2024-07-05", episode_title="The One Where Everybody Finds Out About It")
    assert info.default_options()["capitals"] is False
    # The number, the date and both rows of the name; the spacing and the line breaks stay as they were.
    badge = info.resolve(aired, opts, {})
    assert _shown(badge) == f"SEASON 2 · EPISODE 5 · JUL 5, 2024{TEXT_GAP_BREAK}[THE ONE WHERE EVERYBODY\nFINDS OUT ABOUT IT]" and badge.gap == 20
    assert _shown(info.resolve(aired, {**opts, "number": "0x00", "name": "after", "name_gap": 0, "name_split": 0, "name_limit": 12}, {})) == "2X05 · [THE ONE…]"
    assert info.resolve_variant("", {**opts, "number": "date", "name": "off"}).text == "JUL 19, 2024"
    assert info.resolve(aired, {**opts, "capitals": False, "number": "episode", "name": "off"}, {}).text == "Episode 5"
    # A changed case is a changed badge: the card is drawn again.
    assert info.resolve(_ctx(), {**info.default_options(), "number": "episode", "capitals": True}, {}).signature != \
        info.resolve(_ctx(), {**info.default_options(), "number": "episode"}, {}).signature


def test_episode_info_adds_the_episodes_name():
    info = get_type("episode_info")
    opts = {**info.default_options(), "name": "after"}
    assert _shown(info.resolve(_ctx(), opts, {})) == "S02E05 · [The One]" and _shown(info.resolve_variant("", opts)) == "S02E05 · [Episode Title]"
    assert _shown(info.resolve(_ctx(), {**opts, "name": "before", "separator": "dash"}, {})) == "[The One] - S02E05"
    assert _shown(info.resolve(_ctx(), {**opts, "number": "none"}, {})) == "[The One]"
    # On a line of its own, above or below the number: the separator has no part in it.
    assert _shown(info.resolve(_ctx(), {**opts, "name": "below"}, {})) == "S02E05\n[The One]"
    assert _shown(info.resolve(_ctx(), {**opts, "name": "above", "separator": "dash"}, {})) == "[The One]\nS02E05"
    assert _shown(info.resolve_variant("", {**opts, "name": "below"})) == "S02E05\n[Episode Title]"
    # The name is the server's as it stands, made up or not, whenever the episode airs: out long ago, still to come, or with no air date.
    aired, coming, undated = {"release_date": "2013-09-12"}, {"release_date": "2999-01-01"}, {}
    for when in (aired, {"release_date": TODAY.isoformat()}, coming, undated):
        for current in ("Episode 5", "episode #5", "Episode #2.5", "TBA", "tbd"):
            assert _shown(info.resolve(_ctx(episode_title=current, **when), opts, {})) == f"S02E05 · [{current}]"
    assert _shown(info.resolve(_ctx(episode_title="TBA", **coming), {**opts, "name": "above"}, {})) == "[TBA]\nS02E05"
    # An episode with no number on its badge and no air date still gets one: its name.
    for name_only in ("none", "date"):
        assert _shown(info.resolve(_ctx(episode_title="TBA"), {**opts, "number": name_only}, {})) == "[TBA]"
    # No name on the server: the number goes alone, and with no number there is no badge.
    assert info.resolve(_ctx(episode_title=""), opts, {}).text == "S02E05"
    assert info.resolve(_ctx(episode_title=""), {**opts, "number": "none"}, {}) is None
    # Written as the number too, it is there once, with the air date beside it or not.
    assert info.resolve(_ctx(episode_title="Episode 5", **coming), {**opts, "number": "episode"}, {}).text == "Episode 5"
    assert info.resolve(_ctx(episode_title="Episode 5", **aired), {**opts, "number": "episode_date"}, {}).text == "Episode 5 · Sep 12, 2013"
    assert _shown(info.resolve(_ctx(episode_title="Episode 5", **aired), {**opts, "number": "words"}, {})) == "Season 2 · Episode 5 · [Episode 5]"
    # A name is never cut unless asked; then it is cut at a word's end.
    long = _ctx(episode_title="The One Where Everybody Finds Out About It")
    one_row = {**opts, "name_split": 0}
    assert info.default_options()["name_limit"] == 0 and _shown(info.resolve(long, one_row, {})) == "S02E05 · [The One Where Everybody Finds Out About It]"
    assert _shown(info.resolve(long, {**one_row, "name_limit": 24}, {})) == "S02E05 · [The One Where Everybody…]"


def test_a_card_with_a_made_up_name_is_drawn_again_when_its_server_renames_the_episode(test_db, isolated_overlay_files):
    info = get_type("episode_info")
    cfg = _config({"episode_info": [_card("episode_info", options={**info.default_options(), "name": "after"})]})
    client = CardClient()  # its episodes have no air date, and the names their server made up

    def run():
        engine = _engine(test_db, client, FakeMetadata({}), cfg)
        stats = engine.run()
        engine.flush()
        return stats, {key: ServerOverlayEngine._texts(entry["sig"]) for key, entry in _state_items(test_db).items()}

    stats, texts = run()
    assert stats["applied"] == 3
    assert texts == {"srv|201": "S01E01 · Episode 1", "srv|202": "S01E02 · Episode 2", "srv|203": "S00E01 · Episode 1"}
    # Nothing new on the server: no card goes up again.
    uploaded = len(client.uploads)
    stats, _texts = run()
    assert (stats["current"], stats["refreshed"]) == (3, 0) and len(client.uploads) == uploaded
    # The server has a name for one of them now: the next run writes it on that card.
    client.episodes["2"][0].title = "Pilot"
    stats, texts = run()
    assert (stats["current"], stats["refreshed"]) == (2, 1) and [iid for iid, _raw in client.uploads[uploaded:]] == ["201"]
    assert texts["srv|201"] == "S01E01 · Pilot" and texts["srv|202"] == "S01E02 · Episode 2"
    # An air date still to come changes nothing: the name stays as the server has it, and the card is not sent again.
    client.episodes["2"][1].release_date = "2999-01-01"
    uploaded = len(client.uploads)
    stats, texts = run()
    assert (stats["current"], stats["refreshed"]) == (3, 0) and len(client.uploads) == uploaded and texts["srv|202"] == "S01E02 · Episode 2"
    # The episode it got early is renamed: that card is drawn again.
    client.episodes["2"][1].title = "The One Where It Rains"
    stats, texts = run()
    assert stats["refreshed"] == 1 and texts["srv|202"] == "S01E02 · The One Where It Rains"


def test_episode_info_puts_a_long_name_over_two_rows():
    info = get_type("episode_info")
    opts = {**info.default_options(), "name": "after"}
    long = _ctx(episode_title="The One Where Everybody Finds Out About It")
    assert opts["name_split"] == 30
    # Beside the number: the rows come out even, counting the number on its row.
    assert _shown(info.resolve(long, opts, {})) == "S02E05 · [The One Where\nEverybody Finds Out About It]"
    assert _shown(info.resolve(long, {**opts, "name": "before"}, {})) == "[The One Where Everybody\nFinds Out About It] · S02E05"
    # On its own line the name's two rows are even by themselves: three rows with the number.
    assert _shown(info.resolve(long, {**opts, "name": "below"}, {})) == "S02E05\n[The One Where Everybody\nFinds Out About It]"
    assert _shown(info.resolve(long, {**opts, "name": "above"}, {})) == "[The One Where Everybody\nFinds Out About It]\nS02E05"
    assert _shown(info.resolve(long, {**opts, "number": "none"}, {})) == "[The One Where Everybody\nFinds Out About It]"
    # Not past the mark, no space to break at, or switched off: one row.
    assert _shown(info.resolve(_ctx(episode_title="A" * 30), opts, {})) == "S02E05 · [" + "A" * 30 + "]"
    assert _shown(info.resolve(_ctx(episode_title="Supercalifragilisticexpialidocious"), opts, {})) == "S02E05 · [Supercalifragilisticexpialidocious]"
    assert "\n" not in info.resolve(long, {**opts, "name_split": 0}, {}).text
    assert _shown(info.resolve(long, {**opts, "name_split": 10, "name_limit": 24}, {})) == "S02E05 · [The One\nWhere Everybody…]"   # cut first, then split
    assert _shown(info.resolve_variant("", {**opts, "name_split": 5})) == "S02E05 · [Episode\nTitle]"                             # the preview's sample splits too


def test_episode_info_spaces_the_number_and_the_name():
    info = get_type("episode_info")
    opts = {**info.default_options(), "name": "after"}
    plain = info.resolve(_ctx(), opts, {})
    assert plain.gap == 0 and TEXT_GAP not in plain.text                        # no spacing set: the badge is as it always was
    wide = info.resolve(_ctx(), {**opts, "name_gap": 30}, {})
    assert _shown(wide) == f"S02E05{TEXT_GAP}·{TEXT_GAP}[The One]" and wide.gap == 30 and wide.plain_text == plain.plain_text == "S02E05 · The One"
    assert wide.signature != plain.signature and "|gap=30" in wide.signature
    assert _shown(info.resolve(_ctx(), {**opts, "name_gap": 30, "separator": "colon", "name": "before"}, {})) == f"[The One]:{TEXT_GAP}S02E05"
    stacked = info.resolve(_ctx(), {**opts, "name": "below", "name_gap": -10}, {})
    assert _shown(stacked) == f"S02E05{TEXT_GAP_BREAK}[The One]" and stacked.gap == -10 and stacked.plain_text == "S02E05 ⏎ The One"
    assert info.resolve(_ctx(episode_title=""), {**opts, "name_gap": 30}, {}).gap == 0      # the number alone: nothing to space

    # Drawn: on one line the spacing goes on each side of the separator, stacked it goes between the lines.
    placement = normalize_placement({"horizontal_align": "left", "horizontal_offset": 40, "vertical_align": "top", "vertical_offset": 30}, canvas=CANVAS_CARD)
    card = Image.new("RGB", (1920, 1080), (90, 90, 90))
    size = lambda badge: render_badge(card, badge, placement, ref_width=1920)[1][2:]
    assert size(wide)[0] == pytest.approx(size(plain)[0] + 60, abs=2) and size(wide)[1] == size(plain)[1]
    close = info.resolve(_ctx(), {**opts, "name_gap": -100}, {})
    assert size(close)[0] < size(plain)[0] and size(replace(close, gap=-1000)) == size(close)   # the parts close up, and never overlap
    below = lambda gap, ctx=None: info.resolve(ctx or _ctx(), {**opts, "name": "below", "name_gap": gap}, {})
    assert size(below(25))[1] == pytest.approx(size(below(0))[1] + 25, abs=2) and size(below(25))[0] == size(below(0))[0]
    assert size(below(-10))[1] == pytest.approx(size(below(0))[1] - 10, abs=2)
    assert size(below(-100))[1] > size(plain)[1]                                # stacked lines never share a row
    # The spacing is between the number and the name: the rows of a split name keep their own.
    long = _ctx(episode_title="The One Where Everybody Finds Out About It")
    assert _shown(below(25, long)) == f"S02E05{TEXT_GAP_BREAK}[The One Where Everybody\nFinds Out About It]"
    assert size(below(25, long))[1] == pytest.approx(size(below(0, long))[1] + 25, abs=2)
    beside = lambda gap: info.resolve(long, {**opts, "name_gap": gap}, {})
    assert _shown(beside(40)) == f"S02E05{TEXT_GAP}·{TEXT_GAP}[The One Where\nEverybody Finds Out About It]" and size(beside(40))[1] == size(beside(0))[1]


def test_episode_info_takes_a_wording_of_your_own_when_asked():
    info = get_type("episode_info")
    worded = info.normalize_options({"custom": "true", "text": "  <<title>> · <<runtimeH>>h <<runtimeM>>m  ", "specials": "false", "number": "junk",
                                     "name": "after", "separator": "?", "name_limit": 999, "name_gap": "-500", "date_style": "ymd", "date_separator": "bar",
                                     "capitals": "true", "junk": 1})
    assert worded == {"number": "s00e00", "date_style": "mdy", "date_separator": "bar", "name": "after", "separator": "dot", "name_gap": -100, "name_size": 0,
                      "name_split": 30, "name_limit": 120, "second_name": "off", "second_language": "original", "second_size": 0, "capitals": True,
                      "specials": False, "own_cards": True, "custom": True, "text": "<<title>> · <<runtimeH>>h <<runtimeM>>m"}
    assert info.needs_for(worded) == ("media",)
    assert _shown(info.resolve(_ctx(media=[{"minutes": 64.6}]), worded, {})) == "[THE ONE] · 1H 4M"            # all capitals covers a wording of your own too
    worded = {**worded, "capitals": False}
    # The name in it may shrink to fit the card, like a picked name; the rest keeps its size.
    badge = info.resolve(_ctx(media=[{"minutes": 64.6}]), worded, {})
    assert _shown(badge) == "[The One] · 1h 4m" and badge.plain_text == "The One · 1h 4m" and "|fit=35" in badge.signature
    assert _shown(info.resolve_variant("", {**worded, "text": "<<titleU>> / E<<episode_number0>>"})) == "[EPISODE TITLE] / E05"
    numbers_only = info.resolve(_ctx(), {**worded, "text": "E<<episode_number0>>"}, {})
    assert numbers_only.text == "E05" and "|fit" not in numbers_only.signature
    assert info.resolve(_ctx(media=[]), worded, {}) is None                      # no runtime known: no badge
    assert info.resolve(_ctx(), {**worded, "text": ""}, {}) is None
    # With the switch off the wording is kept and not used.
    assert info.resolve(_ctx(), {**worded, "custom": False, "name": "off"}, {}).text == "S02E05"
    shown = {f["key"]: f.get("show_when") for f in info.schema()}
    assert shown["text"] == {"custom": "true"} and shown["number"] == {"custom": "false"} and shown["specials"] is None


def test_episode_info_is_set_up_in_four_boxes():
    schema = get_type("episode_info").schema()
    fields = {f["key"]: f for f in schema}
    boxes = {}
    for f in schema:
        boxes.setdefault(f["section"], []).append(f["key"])
    assert fields["capitals"]["in_text_card"] == "cell"                         # text styling: drawn in the Text box's free cell, with the font
    # Three boxes on the second row: the number, the name, the second language. Which episodes are badged has the fourth, under them.
    assert boxes == {"Episode number": ["number", "text", "custom", "date_style", "date_separator", "capitals"],
                     "Episode name": ["name", "separator", "name_look", "name_size", "name_length"],
                     "Second language": ["second_name", "second_language", "second_size"], "Episodes": ["specials", "own_cards"]}
    assert list(boxes) == ["Episode number", "Episode name", "Second language", "Episodes"]
    # The two character counts share one cell, and so do the spacing and the size, so the name's box stays two rows tall.
    counts, look = fields["name_length"], fields["name_look"]
    assert counts["kind"] == "pair" and counts["compact"] is True and [(f["key"], f["label"]) for f in counts["pair"]] == [("name_split", "Split at"), ("name_limit", "Cut at")]
    assert look["kind"] == "pair" and look["compact"] is True and [(f["key"], f["label"]) for f in look["pair"]] == [("name_gap", "Spacing"), ("name_size", "Size")]
    # With no number there is nothing to space: the size stands alone in that cell.
    numbered = look["show_when"]["number"]
    assert "none" not in numbered and "s00e00" in numbered and fields["name_size"]["show_when"] == {"name": look["show_when"]["name"], "number": ["none"]}
    # The name's settings stay in view, grayed out, while the wording is typed by hand.
    assert all(f["disabled_when"] == {"custom": "true"}
               for f in (fields["name"], fields["separator"], fields["name_size"], *look["pair"], *counts["pair"], *(fields[key] for key in boxes["Second language"])))
    assert [o["value"] for o in fields["name"]["options"]] == ["off", "after", "before", "above", "below"]
    shown = ["after", "before", "above", "below"]
    assert fields["separator"]["show_when"]["name"] == ["after", "before"] and look["show_when"]["name"] == counts["show_when"]["name"] == shown
    # The second language: where it goes first, then which one and how large once it is shown.
    assert [o["value"] for o in fields["second_name"]["options"]] == ["off", "below", "above", "instead"] and "show_when" not in fields["second_name"]
    assert fields["second_language"]["show_when"] == {"second_name": ["below", "above", "instead"]} and fields["second_size"]["show_when"] == {"second_name": ["below", "above"]}
    languages = [o["value"] for o in fields["second_language"]["options"]]
    assert languages[0] == "original" and {"ja", "ko", "zh-TW", "en", "pt-BR"} <= set(languages) and not {"ar", "he", "hi", "th"} & set(languages)
    # The languages most shows are made in come first, a language's regions together.
    labels = [o["label"] for o in fields["second_language"]["options"]]
    assert labels[:11] == ["Original language", "English", "Japanese", "Spanish (Latin America)", "Spanish (Spain)", "Korean",
                           "Chinese (Simplified)", "Chinese (Traditional)", "Chinese (Hong Kong)", "French", "Turkish"]
    assert len(labels) == 29 and len(set(labels)) == 29 and labels[-1] == "Vietnamese"


class _Names:
    """MetadataProvider stand-in for an episode's name in another language: {(season, number,
    language): name}. A name of None is TMDB not answering."""

    paused = False

    def __init__(self, names):
        self.names, self.asked = names, []

    def episode_name(self, tmdb_id, season, number, language, *, episode_id=None, aired=None, seasons=()):
        self.asked.append((tmdb_id, season, number, language, episode_id, aired, list(seasons)))
        return self.names.get((season, number, language), "")


class _Served:
    """A media server that says which language a library's metadata is in."""

    def __init__(self, language):
        self.language = language

    def library_language(self, library_key):
        return self.language


_JAPANESE_SHOW = {"tmdb_id": 1, "tmdb": {"original_language": "ja", "countries": ["JP"], "season_episode_counts": {"1": 10, "2": 10}}}


def test_episode_info_gives_the_name_a_size_of_its_own():
    info = get_type("episode_info")
    opts = {**info.default_options(), "name": "above"}
    plain = info.resolve(_ctx(), opts, {})
    assert plain.sizes == () and "|sizes" not in plain.signature
    sized = info.resolve(_ctx(), {**opts, "name_size": 30}, {})
    assert sized.text == plain.text and sized.sizes == (30, 0) and sized.signature == plain.signature + "|sizes=30,0"
    # No name on the card: nothing to size.
    assert info.resolve(_ctx(), {**opts, "name": "off", "name_size": 30}, {}).sizes == ()
    assert info.resolve(_ctx(episode_title=""), {**opts, "name_size": 30}, {}).sizes == ()
    assert info.resolve(_ctx(), {**opts, "name": "after", "number": "none", "name_size": 30}, {}).sizes == (30, 0)
    limits = info.normalize_options({"name_size": 9999, "second_size": "-4"})
    assert (limits["name_size"], limits["second_size"]) == (400, 0) and info.default_options()["name_size"] == 0

    placement = normalize_placement({"horizontal_align": "center", "horizontal_offset": 0, "vertical_align": "bottom", "vertical_offset": 30,
                                     "back_color": "#000000FF", "font_color": "#FFFFFFFF", "font_size": 60}, canvas=CANVAS_CARD)

    def drawn_at(badge):
        """The text size of each line's parts, in px of the card."""
        geo = _badge_geometry(badge.text, placement, 1.0, gap=badge.gap, ref_width=1920, sizes=badge.sizes)
        return [[font.size // geo["ss"] for _part, font, *_rest in line["parts"]] for line in geo["lines"]]

    assert drawn_at(plain) == [[60], [60]] and drawn_at(sized) == [[30], [60]]
    assert drawn_at(info.resolve(_ctx(), {**opts, "name_size": 90}, {})) == [[90], [60]]              # the name may be the larger one
    beside = info.resolve(_ctx(), {**opts, "name": "after", "name_size": 30}, {})
    assert drawn_at(beside) == [[60, 30]]                                                             # on the number's line too
    card = Image.new("RGB", (1920, 1080), (90, 90, 90))
    heights = [render_badge(card, info.resolve(_ctx(), {**opts, "name_size": size}, {}), placement, ref_width=1920)[1][3] for size in (30, 0, 90)]
    assert heights[0] < heights[1] < heights[2]
    # The number's own size written out is no change at all.
    same = info.resolve(_ctx(), {**opts, "name_size": 60}, {})
    assert render_badge(card, same, placement, ref_width=1920)[0].tobytes() == render_badge(card, plain, placement, ref_width=1920)[0].tobytes()
    # A long name still gets smaller to fit, from the size it was given.
    long = info.resolve(_ctx(episode_title="The One Where Everybody Finds Out About It And Then Some More Of It " * 2), {**opts, "name_size": 90, "name_split": 0}, {})
    _out, (x, _y, w, _h) = render_badge(card, long, placement, ref_width=1920)
    assert x >= 35 and x + w <= 1920 - 35 and drawn_at(long)[0][0] < 90 and drawn_at(long)[1] == [60]


def test_episode_info_writes_the_name_in_a_second_language():
    info = get_type("episode_info")
    names = _Names({(2, 5, "ja"): "ザ・ワン", (2, 5, "ko"): "더 원"})
    ctx = lambda **kw: _ctx(metadata=names, release_date="2024-03-02", **kw)
    opts = {**info.default_options(), "name": "above", "second_name": "below"}
    below = info.resolve(ctx(), opts, _JAPANESE_SHOW)
    assert _shown(below) == "[The One]\n{ザ・ワン}\nS02E05" and below.signature == "episode|The One ⏎ ザ・ワン ⏎ S02E05|||fit=35"
    assert below.cjk == ("", "jp")                                                  # the second name is drawn the way its language writes
    # The show's original language, asked for by the episode's number and air date, with the show's seasons to look through.
    assert names.asked == [(1, 2, 5, "ja", None, "2024-03-02", [1, 2])]
    assert _shown(info.resolve(ctx(), {**opts, "second_name": "above"}, _JAPANESE_SHOW)) == "{ザ・ワン}\n[The One]\nS02E05"
    instead = info.resolve(ctx(), {**opts, "second_name": "instead"}, _JAPANESE_SHOW)
    assert _shown(instead) == "[ザ・ワン]\nS02E05" and instead.cjk == ("jp", "")       # in the name's place it is the badge's own text
    # It follows the name wherever the name is.
    assert _shown(info.resolve(ctx(), {**opts, "name": "below", "name_gap": 20}, _JAPANESE_SHOW)) == f"S02E05{TEXT_GAP_BREAK}[The One]\n{{ザ・ワン}}"
    assert _shown(info.resolve(ctx(), {**opts, "name": "after"}, _JAPANESE_SHOW)) == "S02E05 · [The One]\n{ザ・ワン}"
    assert _shown(info.resolve(ctx(), {**opts, "name": "before", "second_name": "above"}, _JAPANESE_SHOW)) == "{ザ・ワン}\n[The One] · S02E05"
    assert _shown(info.resolve(ctx(), {**opts, "number": "none"}, _JAPANESE_SHOW)) == "[The One]\n{ザ・ワン}"
    assert _shown(info.resolve(ctx(), {**opts, "capitals": True}, _JAPANESE_SHOW)) == "[THE ONE]\n{ザ・ワン}\nS02E05"
    # A language picked by hand is asked for as it is.
    korean = info.resolve(ctx(), {**opts, "second_language": "ko"}, _JAPANESE_SHOW)
    assert _shown(korean) == "[The One]\n{더 원}\nS02E05" and names.asked[-1][3] == "ko" and korean.cjk == ("", "kr")
    assert info.normalize_options({"second_language": "xx", "second_name": "sideways"})["second_language"] == "original"
    assert info.normalize_options({"second_language": "zh-TW", "second_name": "instead"})["second_name"] == "instead"

    # What it asks the engine for: TMDB's names, and the show's details for its original language.
    assert info.needs_for(opts) == ("tmdb", "details", "episode_names") and info.needs_for({**opts, "second_language": "ko"}) == ("tmdb", "episode_names")
    asked = len(names.asked)
    for off in ({**opts, "second_name": "off"}, {**opts, "name": "off"}, {**opts, "custom": True}):
        assert info.needs_for(off) in ((), ("media",)) and "ザ" not in info.resolve(ctx(media=[{"minutes": 30}]), off, _JAPANESE_SHOW).text
    assert len(names.asked) == asked                                                # and TMDB is not asked

    # No name in that language: the card keeps the name it has, in its place too.
    assert _shown(info.resolve(ctx(), {**opts, "second_language": "fr"}, _JAPANESE_SHOW)) == "[The One]\nS02E05"
    assert info.resolve(ctx(), {**opts, "second_language": "fr"}, _JAPANESE_SHOW).cjk == () and info.resolve(ctx(), {**opts, "second_name": "off"}, _JAPANESE_SHOW).cjk == ()
    assert _shown(info.resolve(ctx(), {**opts, "second_language": "fr", "second_name": "instead"}, _JAPANESE_SHOW)) == "[The One]\nS02E05"
    # A name that reads the same in both is written once.
    assert _shown(info.resolve(_ctx(metadata=_Names({(2, 5, "ja"): "the one!"})), opts, _JAPANESE_SHOW)) == "[The One]\nS02E05"
    # The server has no name for the episode, TMDB has one in the second language: that is the name.
    assert _shown(info.resolve(_ctx(metadata=names, episode_title=""), opts, _JAPANESE_SHOW)) == "[ザ・ワン]\nS02E05"
    # A name the server made up is written as it stands, with the second one under it.
    assert _shown(info.resolve(_ctx(metadata=names, episode_title="TBA", release_date="2999-01-01"), opts, _JAPANESE_SHOW)) == "[TBA]\n{ザ・ワン}\nS02E05"
    assert _shown(info.resolve(ctx(episode_title="Episode 5"), opts, _JAPANESE_SHOW)) == "[Episode 5]\n{ザ・ワン}\nS02E05"
    # A script the renderer cannot write is left out.
    arabic = {"tmdb_id": 1, "tmdb": {"original_language": "ar", "countries": ["EG"]}}
    assert _shown(info.resolve(_ctx(metadata=_Names({(2, 5, "ar"): "الحلقة الخامسة"})), opts, arabic)) == "[The One]\nS02E05"
    # Specials are looked for among the specials only.
    names.asked.clear()
    info.resolve(ctx(season=0, episode=3), opts, _JAPANESE_SHOW)
    assert names.asked == [(1, 0, 3, "ja", None, "2024-03-02", [])]
    # The episode's own TMDB id goes along when the server gives one.
    info.resolve(ctx(episode_tmdb_id=777), opts, _JAPANESE_SHOW)
    assert names.asked[-1][4] == 777


def test_the_second_language_is_skipped_where_the_server_already_names_the_show_in_it():
    info = get_type("episode_info")
    opts = {**info.default_options(), "name": "above", "second_name": "below"}
    english_show = {"tmdb_id": 2, "tmdb": {"original_language": "en", "countries": ["US"]}}
    for served, meta, picked, written in (
        ("en-US", english_show, "original", False),      # an English show in an English library: its original name is the name
        ("en-US", _JAPANESE_SHOW, "original", True),
        ("ja", _JAPANESE_SHOW, "original", False),
        ("de", english_show, "original", True),          # the same show in a German library has an original name to show
        ("en-US", _JAPANESE_SHOW, "en", False),          # English picked by hand over an English library
        ("pt-PT", _JAPANESE_SHOW, "pt-BR", True),        # two regions of one language are two languages
        ("", _JAPANESE_SHOW, "original", True),          # a server that does not say: asked
    ):
        names = _Names({(2, 5, "ja"): "ザ・ワン", (2, 5, "en"): "Number Five", (2, 5, "pt-BR"): "O Único"})
        badge = info.resolve(_ctx(metadata=names, client=_Served(served)), {**opts, "second_language": picked}, meta)
        assert ("{" in _shown(badge)) is written and bool(names.asked) is written, (served, picked)
    # No answer from the server about its language is no reason to leave the name out.
    class Broken:
        def library_language(self, library_key):
            raise ConnectionError("down")
    assert "{" in _shown(info.resolve(_ctx(metadata=_Names({(2, 5, "ja"): "ザ・ワン"}), client=Broken()), opts, _JAPANESE_SHOW))


def test_a_show_is_asked_for_in_the_region_its_original_language_is_written_in():
    assert original_languages("ko", ["KR"]) == ["ko"] and original_languages("", ["US"]) == [] and original_languages(None, []) == []
    assert original_languages("zh", ["TW"]) == ["zh-TW", "zh-CN", "zh-HK"] and original_languages("zh", ["CN"]) == ["zh-CN", "zh-TW", "zh-HK"]
    assert original_languages("zh", ["HK", "CN"])[0] == "zh-HK" and original_languages("cn", [])[0] == "zh-HK"     # cn is Cantonese on TMDB
    assert original_languages("pt", ["BR"]) == ["pt-BR", "pt-PT"] and original_languages("pt", ["PT"]) == ["pt-PT", "pt-BR"]
    assert original_languages("es", ["ES"]) == ["es-ES", "es-MX"] and original_languages("es", ["AR"]) == ["es-MX", "es-ES"] and original_languages("es", [])[0] == "es-ES"
    # The next region is asked when the first has no name.
    info = get_type("episode_info")
    names = _Names({(2, 5, "zh-CN"): "第五个"})
    taiwanese = {"tmdb_id": 3, "tmdb": {"original_language": "zh", "countries": ["TW"]}}
    badge = info.resolve(_ctx(metadata=names), {**info.default_options(), "name": "above", "second_name": "below"}, taiwanese)
    assert _shown(badge) == "[The One]\n{第五个}\nS02E05" and [asked[3] for asked in names.asked] == ["zh-TW", "zh-CN"]
    assert badge.cjk == ("", "sc")                                                  # the face of the region that had the name


def test_a_card_is_left_as_it_is_while_tmdb_does_not_answer_for_the_second_name():
    info = get_type("episode_info")
    opts = {**info.default_options(), "name": "above", "second_name": "below"}
    with pytest.raises(Unavailable):
        info.resolve(_ctx(metadata=_Names({(2, 5, "ja"): None})), opts, _JAPANESE_SHOW)
    # The show itself is not on TMDB, or there is no key: the name alone. TMDB gave up during the run: unknown.
    names = _Names({})
    assert _shown(info.resolve(_ctx(metadata=names), opts, {})) == "[The One]\nS02E05" and names.asked == []
    names.paused = True
    with pytest.raises(Unavailable):
        info.resolve(_ctx(metadata=names), opts, {})
    assert _shown(info.resolve(_ctx(), opts, _JAPANESE_SHOW)) == "[The One]\nS02E05"          # no engine behind the item (a preview)


def test_the_second_language_has_a_size_of_its_own_and_a_sample_in_the_preview():
    info = get_type("episode_info")
    names = _Names({(2, 5, "ja"): "ザ・ワン"})
    opts = {**info.default_options(), "name": "above", "second_name": "below"}
    size_of = lambda **over: info.resolve(_ctx(metadata=names), {**opts, **over}, _JAPANESE_SHOW).sizes
    assert size_of() == () and size_of(second_size=30) == (0, 30) and size_of(name_size=50) == (50, 50) and size_of(name_size=50, second_size=30) == (50, 30)
    # In the name's place it is the name: the name's size.
    assert size_of(name_size=50, second_size=30, second_name="instead") == (50, 0)
    assert info.resolve(_ctx(metadata=names), {**opts, "second_size": 30}, _JAPANESE_SHOW).signature.endswith("|fit=35|sizes=0,30")
    # The preview shows the picked language, Japanese for the original one.
    assert _shown(info.resolve_variant("", opts)) == "[Episode Title]\n{エピソードのタイトル}\nS02E05"
    assert _shown(info.resolve_variant("", {**opts, "second_language": "ko", "second_name": "above"})) == "{에피소드 제목}\n[Episode Title]\nS02E05"
    assert _shown(info.resolve_variant("", {**opts, "second_language": "de", "second_name": "instead"})) == "[Titel der Folge]\nS02E05"
    assert [info.resolve_variant("", {**opts, "second_language": code}).cjk for code in ("original", "ko", "zh-TW", "zh-CN", "de")] == [
        ("", "jp"), ("", "kr"), ("", "tc"), ("", "sc"), ()]
    assert _shown(info.resolve_variant("", {**opts, "name": "off"})) == "S02E05" and info.resolve_variant("", {**opts, "second_size": 30}).sizes == (0, 30)


def test_a_name_written_without_spaces_goes_over_two_rows_between_two_characters():
    # A full-width character counts as two: this name is 31 characters and 62 wide.
    name = "何も上手くいかない時って誰だって？決まってるさただひたすら走るんだよ"
    assert _two_rows(name, 80) == [name] and _two_rows(name, 0) == [name]
    assert _two_rows(name, 30) == ["何も上手くいかない時って誰だって？", "決まってるさただひたすら走るんだよ"]       # after the question mark, close to the middle
    # No row starts with a small kana, a long vowel mark or a closing bracket, and none ends with an opening one.
    assert _two_rows("あいうえおかきっくけこさしすせ", 10) == ["あいうえおかきっ", "くけこさしすせ"]
    assert _two_rows("あいうえおか「きくけこさし」", 10) == ["あいうえおか", "「きくけこさし」"]
    # Korean keeps its words whole where it can, and text with spaces breaks at them.
    assert _two_rows("누구에게나 뭐 하나 제대로 안 풀릴 때가 있는데", 20) == ["누구에게나 뭐 하나 제대로", "안 풀릴 때가 있는데"]
    assert _two_rows("The One Where Everybody Finds Out About It", 30) == ["The One Where Everybody", "Finds Out About It"]
    assert _two_rows("Supercalifragilisticexpialidocious", 10) == ["Supercalifragilisticexpialidocious"]
    # A cut counts the same way.
    assert _short("エピソードのタイトルがとても長い", 10) == "エピソード…" and _short("The One Where Everybody Finds Out", 12) == "The One…"
    info = get_type("episode_info")
    opts = {**info.default_options(), "name": "above", "second_name": "below"}
    badge = info.resolve(_ctx(metadata=_Names({(2, 5, "ja"): name})), opts, _JAPANESE_SHOW)
    assert _shown(badge) == "[The One]\n{何も上手くいかない時って誰だって？\n決まってるさただひたすら走るんだよ}\nS02E05"
    assert _shown(info.resolve(_ctx(metadata=_Names({(2, 5, "ja"): name})), {**opts, "name_limit": 12, "name_split": 0}, _JAPANESE_SHOW)) == "[The One]\n{何も上手くい…}\nS02E05"


def test_each_name_gets_smaller_by_itself_to_stay_off_the_cards_sides():
    placement = normalize_placement({"horizontal_align": "center", "horizontal_offset": 0, "vertical_align": "bottom", "vertical_offset": 30,
                                     "back_color": "#000000FF", "font_color": "#FFFFFFFF", "font_size": 60}, canvas=CANVAS_CARD)
    long = "Everyone Knows What It's Like When Nothing Goes Right, but What Do I Do When That Happens? Why, It's Obvious!"
    badge = OverlayBadge(key="e", text=f"{TEXT_FIT}Short Name{TEXT_FIT_END}\n{TEXT_FIT_ALT}{long}{TEXT_FIT_END}\nS01E01", sizes=(0, 50))
    geo = _badge_geometry(badge.text, placement, 1.0, ref_width=1920, sizes=badge.sizes)
    name, second, number = ([font.size // geo["ss"] for _part, font, *_rest in line["parts"]] for line in geo["lines"])
    assert name == [60] and number == [60] and 10 < second[0] < 50                # only the line that was too wide
    card = Image.new("RGB", (1920, 1080), (90, 90, 90))
    _out, (x, _y, w, _h) = render_badge(card, badge, placement, ref_width=1920)
    assert x >= 35 and x + w <= 1920 - 35 and w > 1850 - 30
    # Both too wide: both fit, each from its own size.
    both = OverlayBadge(key="e", text=f"{TEXT_FIT}{long}{TEXT_FIT_END}\n{TEXT_FIT_ALT}{long} {long}{TEXT_FIT_END}\nS01E01", sizes=(0, 50))
    geo = _badge_geometry(both.text, placement, 1.0, ref_width=1920, sizes=both.sizes)
    name, second, number = ([font.size // geo["ss"] for _part, font, *_rest in line["parts"]] for line in geo["lines"])
    assert name[0] < 60 and second[0] < name[0] and number == [60]
    _out, (x, _y, w, _h) = render_badge(card, both, placement, ref_width=1920)
    assert x >= 35 and x + w <= 1920 - 35
    assert both.plain_text.count("⏎") == 2 and TEXT_FIT_ALT not in both.plain_text and both.signature.endswith("|fit=35|sizes=0,50")


def test_japanese_korean_and_chinese_names_are_drawn_by_a_bundled_font():
    from services.overlays import render
    from services.overlays.render import stand_in_mark

    for name in ("RobotoCondensed-Variable", "Inter-Bold", "BebasNeue-Regular"):
        font = render._load_font(render.resolve_font_path(name), 60, "")
        for ch in "無の〜アー무화个個「」？！・、。":
            used = render._font_for(ch, font)
            assert used is not font and used.path.endswith("NotoSansCJK-Bold.ttc") and used.size == font.size, (name, ch)
    assert render._font_for("♪", font).path.endswith("DejaVuSans.ttf")          # what the other stand-ins have stays theirs
    placement = normalize_placement({"horizontal_align": "center", "horizontal_offset": 0, "vertical_align": "bottom", "vertical_offset": 30,
                                     "back_enabled": False, "font_color": "#FFFFFFFF", "font_size": 60}, canvas=CANVAS_CARD)
    badge = OverlayBadge(key="e", text=f"{TEXT_FIT_ALT}無職転生{TEXT_FIT_END}")
    assert stand_in_mark(badge, placement) == "|glyphs=1"
    # Four characters of four different shapes: none is the empty box a missing one would be.
    card = Image.new("RGB", (1920, 1080), (90, 90, 90))
    drawn = lambda badge: render_badge(card, badge, placement, ref_width=1920)[0].tobytes()  # noqa: E731
    assert len({drawn(OverlayBadge(key="e", text=ch)) for ch in "無職転生"}) == 4
    # A full-width space in a name from TMDB is written as a plain one.
    info = get_type("episode_info")
    opts = {**info.default_options(), "name": "above", "second_name": "below"}
    assert _shown(info.resolve(_ctx(metadata=_Names({(2, 5, "ja"): "第5話\u3000帰還 "})), opts, _JAPANESE_SHOW)) == "[The One]\n{第5話 帰還}\nS02E05"


def test_a_character_the_three_share_is_drawn_the_way_its_language_writes_it():
    from services.overlays.render import stand_in_mark

    assert [cjk_face(code) for code in ("ja", "ja-JP", "ko", "zh", "zh-CN", "zh-SG", "zh-TW", "zh-Hant", "zh_HK", "cn")] == [
        "jp", "jp", "kr", "sc", "sc", "sc", "tc", "tc", "hk", "hk"]                       # cn is TMDB's Cantonese
    assert [cjk_face(code) for code in ("en-US", "pt-BR", "", None)] == ["", "", "", ""]
    placement = normalize_placement({"horizontal_align": "center", "horizontal_offset": 0, "vertical_align": "center", "vertical_offset": 0,
                                     "back_enabled": False, "font_color": "#FFFFFFFF", "font_size": 200}, canvas=CANVAS_CARD)
    card = Image.new("RGB", (1920, 1080), (90, 90, 90))
    drawn = lambda badge: render_badge(card, badge, placement, ref_width=1920)[0].tobytes()  # noqa: E731
    # 骨 is one character with three shapes: Japanese, Simplified Chinese, Traditional Chinese.
    bone = {face: drawn(OverlayBadge(key="e", text="骨", cjk=(face,))) for face in ("", "jp", "kr", "sc", "tc", "hk")}
    assert bone[""] == bone["jp"] and len({bone["jp"], bone["sc"], bone["tc"]}) == 3      # no language known: the Japanese one
    assert drawn(OverlayBadge(key="e", text="骨", cjk=("nowhere",))) == bone["jp"]
    # Kana and Hangul are the same in every face, and so is what the badge's own font draws.
    for text in ("あア", "한글", "Red Light"):
        assert drawn(OverlayBadge(key="e", text=text, cjk=("sc",))) == drawn(OverlayBadge(key="e", text=text)), text
    # The name and the second name each have their own.
    both = f"{TEXT_FIT}骨{TEXT_FIT_END}\n{TEXT_FIT_ALT}骨{TEXT_FIT_END}"
    mixed, plain = drawn(OverlayBadge(key="e", text=both, cjk=("sc", "tc"))), drawn(OverlayBadge(key="e", text=both))
    assert mixed != plain and mixed != drawn(OverlayBadge(key="e", text=both, cjk=("tc", "sc"))) and plain == drawn(OverlayBadge(key="e", text=both, cjk=("jp", "jp")))
    assert measure_badge(OverlayBadge(key="e", text=both, cjk=("sc", "tc")), placement)[2] > 0
    # A named face is part of what was drawn, where the bundled font draws something.
    assert stand_in_mark(OverlayBadge(key="e", text=both, cjk=("sc", "tc")), placement) == "|glyphs=1|cjk=sc,tc"
    assert stand_in_mark(OverlayBadge(key="e", text=both, cjk=("", "tc")), placement) == "|glyphs=1|cjk=,tc"
    assert stand_in_mark(OverlayBadge(key="e", text=both), placement) == "|glyphs=1"
    assert stand_in_mark(OverlayBadge(key="e", text="S01E01 ●", cjk=("sc", "tc")), placement) == "|glyphs=1"
    assert stand_in_mark(OverlayBadge(key="e", text="S01E01", cjk=("sc", "tc")), placement) == ""


def _season(*episodes):
    return {"episodes": [{"episode_number": number, "id": tmdb_id, "name": name, "air_date": aired} for number, tmdb_id, name, aired in episodes]}


def test_tmdb_names_an_episode_in_another_language(test_db, isolated_overlay_files, monkeypatch):
    calls = []
    seasons = {
        ("1", "ja"): _season((1, 11, "始まり", "2024-01-05"), (2, 12, "第2話", "2024-01-12"), (3, 13, "", "2024-01-19"), (4, 14, "第4話", "2023-09-01")),
        ("2", "ja"): _season((1, 21, "帰還", "2025-01-03"), (2, 22, "決戦", "2025-01-10")),
    }

    def fake_get(url, params=None, timeout=None):
        season = url.rsplit("/season/", 1)[-1]
        calls.append((season, params.get("language")))
        return _Resp(seasons[(season, params["language"])]) if (season, params["language"]) in seasons else _Resp({}, 404)

    t0 = time.mktime((2024, 2, 1, 12, 0, 0, 0, 0, -1))  # the season's episodes aired in the weeks before
    provider = MetadataProvider("key", now=t0, db=test_db, names=True)
    monkeypatch.setattr(provider._session, "get", fake_get)
    assert provider.episode_name(7, 1, 1, "ja", aired="2024-01-05") == "始まり"
    assert provider.episode_name(7, 1, 1, "ja", aired="2024-01-06T00:00:00Z") == "始まり"        # a day apart is the same airing
    assert provider.episode_name(7, 1, 1, "ja") == "始まり" and calls == [("1", "ja")]            # one request for the season
    # What TMDB writes for an episode it has no name for is no name.
    assert provider.episode_name(7, 1, 2, "ja", aired="2024-01-12") == "" and provider.episode_name(7, 1, 3, "ja") == "" and provider.episode_name(7, 1, 9, "ja") == ""
    assert calls == [("1", "ja")]                                                                # asked in this run: not again
    # The server numbers the show another way: its S01E05 aired the day TMDB's S02E02 did.
    assert provider.episode_name(7, 1, 5, "ja", aired="2025-01-10", seasons=[1, 2]) == "決戦" and calls == [("1", "ja"), ("2", "ja")]
    assert provider.episode_name(7, 1, 1, "ja", aired="2025-01-03", seasons=[1, 2]) == "帰還"      # the same number on another day is not the episode
    assert provider.episode_name(7, 1, 1, "ja", aired="2030-01-01", seasons=[1, 2]) == ""
    # A server that gives the episode's own TMDB id is taken at its word.
    assert provider.episode_name(7, 1, 2, "ja", episode_id=22, aired="2024-01-12", seasons=[1, 2]) == "決戦"
    assert provider.episode_name(7, 1, 1, "ja", episode_id=99, aired="2024-01-05", seasons=[1, 2]) == ""
    # A season TMDB does not have, and a language nothing is written in.
    assert provider.episode_name(7, 3, 1, "ja") == "" and provider.episode_name(7, 1, 1, "") == "" and provider.episode_name(None, 1, 1, "ja") == ""
    assert provider.stats["requests"] == 3 and len(calls) == 3
    provider.flush()

    # The next day: a season with every name there is kept, and so is one whose nameless episode aired long ago.
    seasons[("1", "ja")] = _season((1, 11, "始まり", "2024-01-05"), (2, 12, "約束", "2024-01-12"), (3, 13, "", "2024-01-19"), (4, 14, "第4話", "2023-09-01"))
    later = MetadataProvider("key", now=t0 + NAMES_RETRY_SECONDS + 60, db=test_db, names=True)
    monkeypatch.setattr(later._session, "get", fake_get)
    assert later.episode_name(7, 2, 1, "ja", aired="2025-01-03") == "帰還" and later.episode_name(7, 1, 4, "ja", aired="2023-09-01") == "" and len(calls) == 3
    # A nameless episode of the last weeks has its season asked again, once.
    assert later.episode_name(7, 1, 2, "ja", aired="2024-01-12") == "約束" and later.episode_name(7, 1, 3, "ja") == "" and len(calls) == 4
    # Within the day it is not asked again, and a run that reads no names does not load them.
    soon = MetadataProvider("key", now=t0 + 3600, db=test_db, names=True)
    monkeypatch.setattr(soon._session, "get", fake_get)
    assert soon.episode_name(7, 1, 2, "ja") == "" and len(calls) == 4
    assert not any(key.startswith("names:") for key in MetadataProvider("key", db=test_db)._kept) and any(key.startswith("names:") for key in soon._kept)
    # TMDB down: a kept answer still serves, a season never asked for is unknown.
    down = MetadataProvider("key", now=t0 + 30 * 86400, db=test_db, names=True)
    monkeypatch.setattr(down._session, "get", lambda *a, **k: (_ for _ in ()).throw(ConnectionError("down")))
    assert down.episode_name(7, 2, 2, "ja") == "決戦" and down.episode_name(7, 1, 1, "ko") is None


class _NamedMetadata(FakeMetadata):
    """FakeMetadata that names episodes in another language too: {(season, number, language): name}."""

    paused = False

    def __init__(self, by_id, names):
        super().__init__(by_id)
        self.names = names

    def for_item(self, ctx):
        meta = super().for_item(ctx)
        return {**meta, "tmdb_id": ctx.tmdb_id} if meta else meta

    def episode_name(self, tmdb_id, season, number, language, **_kw):
        return self.names.get((season, number, language), "") if self.names is not None else None


def test_a_run_writes_the_second_language_on_the_cards(test_db, isolated_overlay_files):
    client = CardClient()
    client.episodes = {"2": [_episode(201, 1, 1, title="Red Light, Green Light", released="2021-09-17"), _episode(202, 1, 2, title="Hell", released="2021-09-17")]}
    client.own = {e.item_id: {f"metadata://card/{e.item_id}": _card_bytes()} for e in client.episodes["2"]}
    info = get_type("episode_info")
    stacked = _config({"episode_info": [_card("episode_info", options={**info.default_options(), "name": "above", "second_name": "below"})]})
    korean = {1: {"original_language": "ko", "countries": ["KR"], "season_episode_counts": {"1": 9}}}
    engine = _engine(test_db, client, _NamedMetadata(korean, {(1, 1, "ko"): "무궁화 꽃이 피던 날"}), stacked)
    stats = engine.run()
    engine.flush()
    assert stats["applied"] == 2 and stats["unanswered"] == 0 and len(client.uploads) == 2
    state = _state_items(test_db)
    assert state["srv|201"]["sig"].startswith("episode_info:episode|Red Light, Green Light ⏎ 무궁화 꽃이 피던 날 ⏎ S01E01|")
    assert state["srv|202"]["sig"].startswith("episode_info:episode|Hell ⏎ S01E02|")                 # TMDB has no Korean name for it: its own name alone

    # TMDB away: the cards stay as they are, none is drawn again without its second name.
    client.uploads.clear()
    away = _engine(test_db, client, _NamedMetadata(korean, None), stacked)
    stats = away.run()
    away.flush()
    assert stats["unanswered"] == 2 and stats["refreshed"] == 0 and client.uploads == [] and _state_items(test_db) == state
    # TMDB names the second episode: that card alone is drawn again.
    named = _engine(test_db, client, _NamedMetadata(korean, {(1, 1, "ko"): "무궁화 꽃이 피던 날", (1, 2, "ko"): "지옥"}), stacked)
    stats = named.run()
    named.flush()
    assert (stats["current"], stats["refreshed"]) == (1, 1) and [iid for iid, _raw in client.uploads] == ["202"]

    # A library in Traditional Chinese: its own names are drawn that way, the second name its own.
    class Taiwanese(CardClient):
        def library_language(self, library_key):
            return "zh-TW"

    there = Taiwanese()
    there.episodes = {"2": [_episode(201, 1, 1, title="一二三，木頭人", released="2021-09-17"), _episode(202, 1, 2, title="Hell", released="2021-09-17")]}
    there.own = {e.item_id: {f"metadata://card/{e.item_id}": _card_bytes()} for e in there.episodes["2"]}
    engine = _engine(test_db, there, _NamedMetadata(korean, {(1, 1, "ko"): "무궁화 꽃이 피던 날"}), stacked)
    engine.run()
    engine.flush()
    state = _state_items(test_db)
    assert "一二三，木頭人 ⏎ 무궁화 꽃이 피던 날 ⏎ S01E01|" in state["srv|201"]["sig"] and "|glyphs=1|cjk=tc,kr" in state["srv|201"]["sig"]
    assert "|glyphs" not in state["srv|202"]["sig"] and "|cjk" not in state["srv|202"]["sig"]     # nothing the bundled font draws

    # Only a run that writes a second language reads TMDB's episode names.
    assert ServerOverlayEngine(test_db, stacked, instances=[INSTANCE], library_configs=LIBRARIES, client_factory=lambda inst: client).metadata.want_names is True
    plain = _config({"episode_info": [_card("episode_info", options={**info.default_options(), "name": "above"})]})
    assert ServerOverlayEngine(test_db, plain, instances=[INSTANCE], library_configs=LIBRARIES, client_factory=lambda inst: client).metadata.want_names is False


def test_what_tmdb_writes_for_an_episode_without_a_name():
    for name, number in (("Episode 5", 5), ("Avsnitt 5", 5), ("Folge 5", 5), ("Capítulo 5", 5), ("第5話", 5), ("第 5 集", 5), ("5화", 5), ("5. Bölüm", 5), ("פרק 5", 5),
                         ("Episode #1.5", 5), ("5", 5), ("TBA", 5), ("tbd", 5), ("", 5), (None, 5)):
        assert stand_in_name(name, number), name
    for name, number in (("Episode 5", 6), ("The One", 5), ("Chapter Five", 5), ("5 Days Later", 5), ("Catch 22", 5), ("第5話 帰還", 5), ("Episode 5", None)):
        assert not stand_in_name(name, number), name


def test_wording_variables_on_a_card():
    found = text_vars.values(_ctx(ratings={"audience": 8.0}, release_date="2024-03-02", media=[{"minutes": 47.0}]), {"tmdb": {"vote_average": 9.0, "vote_count": 9}})
    assert (found["title"], found["show_title"], found["season_number"], found["episode_number"], found["runtime"], found["versions"]) == ("The One", "Live", 2, 5, 47.0, 1)
    assert not {"tmdb_rating", "episode_count", "total_runtime", "edition"} & set(found)
    assert text_vars.fill("S<<season_number0>>E<<episode_number0>> <<episode_numberW>>", found) == "S02E05 five"
    assert text_vars.sample("<<title>> E<<episode_number>>", card=True) == "Episode Title E5" and text_vars.sample("<<title>>") == "Movie Title"
    assert text_vars.sample("<<tmdb_rating>>", card=True) == ""


def test_a_custom_card_badge_reads_the_shows_tags_and_the_episodes_own_facts():
    from services.overlays.rules import rule_holds
    from datetime import date

    custom = get_type("custom")
    rule = lambda field, op, value: {"field": field, "op": op, "value": value}  # noqa: E731
    today = date(2024, 3, 5)
    ctx = _ctx(ratings={"audience": 8.5}, release_date="2024-03-02", media=[{"resolution": "4k", "path": "/tv/Live S02E05 [Remux].mkv"}, {"resolution": "720", "path": "/tv/Live S02E05.mkv"}])
    assert rule_holds(rule("released", "within", 7), ctx, {}, today) and not rule_holds(rule("released", "within", 2), ctx, {}, today)
    assert rule_holds(rule("audience_rating", "gte", 8), ctx, {}, today)
    assert rule_holds(rule("title", "contains", "the one"), ctx, {}, today) and rule_holds(rule("title", "is", "Live"), ctx, {}, today)
    assert rule_holds(rule("resolution", "is", "4k"), ctx, {}, today) and rule_holds(rule("filename", "contains", "remux"), ctx, {}, today)  # one of its files will do
    assert rule_holds(rule("versions", "is", 2), ctx, {}, today)
    # The switches that pick posters do not hold a card overlay back.
    opts = custom.normalize_options({"badge": "text", "movies": False, "shows": False,
                                     "badges": [{"id": "0000000a", "name": "New", "text": "NEW · E<<episode_number>>", "rules": [rule("audience_rating", "gte", 8)]}]})
    assert custom.resolve(ctx, opts, {}).text == "NEW · E5"
    assert custom.resolve(_ctx(season=None, episode=None), opts, {}) is None
    assert custom.preview_badge("0000000a", opts, CANVAS_CARD).text == "NEW · E5" and custom.resolve_variant("0000000a", opts) is None  # a poster's sample has no episode number


# ── drawing on a card ────────────────────────────────────────────────────────

def test_a_cards_edge_band_can_start_at_the_bottom():
    badge = OverlayBadge(key="e", text="S02E05")
    card = Image.new("RGB", (1920, 1080), (90, 90, 90))
    top = normalize_placement({"vertical_align": "bottom", "vertical_offset": 30, "back_style": "band", "gradient_start": "#000000FF",
                               "gradient_band_height": 300, "font_color": "#5A5A5AFF"}, canvas=CANVAS_CARD)       # text in the card's gray: only the band shows
    assert top["gradient_band_edge"] == "top"
    bottom = normalize_placement({**top, "gradient_band_edge": "bottom"}, canvas=CANVAS_CARD)
    assert bottom["gradient_band_edge"] == "bottom" and normalize_placement({**top, "gradient_band_edge": "left"}, canvas=CANVAS_CARD)["gradient_band_edge"] == "top"
    assert "gradient_band_edge" not in normalize_placement({**top, "gradient_band_edge": "bottom"})                 # a poster has no edge to pick

    down, _ = render_badge(card, badge, top, ref_width=1920)
    up, rect = render_badge(card, badge, bottom, ref_width=1920)
    # Solid at the bottom edge, fading upward, the top of the card untouched.
    assert up.getpixel((100, 1079))[0] < 10 and up.getpixel((100, 1080 - 296))[0] > 80 and up.getpixel((100, 600)) == (90, 90, 90) and up.getpixel((100, 0)) == (90, 90, 90)
    # The mirror of the top band, row for row (away from the badge's own text).
    assert all(up.getpixel((100, 1079 - y)) == down.getpixel((100, y)) for y in range(0, 320, 7))
    # The offset is counted up from the bottom edge; the side insets narrow it as they do at the top.
    lifted, _ = render_badge(card, badge, normalize_placement({**bottom, "gradient_band_offset": 50, "gradient_band_left": 400}, canvas=CANVAS_CARD), ref_width=1920)
    assert lifted.getpixel((1700, 1079)) == (90, 90, 90) and lifted.getpixel((1700, 1079 - 50))[0] < 10 and lifted.getpixel((100, 1079 - 50)) == (90, 90, 90)
    # One band per edge: a top band and a bottom band both show, and two at the bottom never stack.
    other = OverlayBadge(key="r", text="9.2")
    both, _rects = render_badges(card, [(badge, bottom), (other, top)], ref_width=1920)
    assert both.getpixel((100, 0))[0] < 10 and both.getpixel((100, 1079))[0] < 10
    half = normalize_placement({**bottom, "gradient_start": "#00000080"}, canvas=CANVAS_CARD)
    twice, _rects = render_badges(card, [(badge, half), (other, half)], ref_width=1920)
    assert twice.getpixel((100, 1075)) == render_badge(card, badge, half, ref_width=1920)[0].getpixel((100, 1075))
    assert rect[1] + rect[3] == 1080 - 30                                                                            # the badge itself stays where it was put


def _ink_columns(img, rows):
    """The first and last column holding white ink in the given rows of a drawn badge."""
    hits = [x for x in range(img.width) if any(img.getpixel((x, y))[0] > 200 for y in rows)]
    return (hits[0], hits[-1]) if hits else None


def test_a_badge_stacks_its_lines():
    placement = normalize_placement({"horizontal_align": "right", "horizontal_offset": 40, "vertical_align": "bottom", "vertical_offset": 30,
                                     "back_color": "#000000FF", "font_color": "#FFFFFFFF"}, canvas=CANVAS_CARD)
    card = Image.new("RGB", (1920, 1080), (90, 90, 90))
    _one, (x1, y1, w1, h1) = render_badge(card, OverlayBadge(key="e", text="S02E05"), placement, ref_width=1920)
    _name, (_xn, _yn, wn, hn) = render_badge(card, OverlayBadge(key="e", text="The One Where It Rains"), placement, ref_width=1920)
    out, (x2, y2, w2, h2) = render_badge(card, OverlayBadge(key="e", text="S02E05\nThe One Where It Rains"), placement, ref_width=1920)
    # As wide as its widest line, one line taller, and still anchored to the same corner.
    assert w2 == wn and hn == h1 and h1 < h2 < 2 * h1 + h1
    assert x2 + w2 == x1 + w1 and y2 + h2 == y1 + h1
    # Anchored to the right, both lines end at the same edge and the short one starts further in.
    top, bottom = _ink_columns(out, range(y2, y2 + h2 // 2)), _ink_columns(out, range(y2 + h2 // 2, y2 + h2))
    assert abs(top[1] - bottom[1]) <= 6 and top[0] > bottom[0] + 100
    left = {**placement, "horizontal_align": "left"}
    out, (x3, y3, _w3, h3) = render_badge(card, OverlayBadge(key="e", text="S02E05\nThe One Where It Rains"), left, ref_width=1920)
    top, bottom = _ink_columns(out, range(y3, y3 + h3 // 2)), _ink_columns(out, range(y3 + h3 // 2, y3 + h3))
    assert abs(top[0] - bottom[0]) <= 6 and top[1] < bottom[1] - 100
    # An item's signature keeps one badge per line: the break is written out.
    sig = OverlayBadge(key="e", text="S02E05\nThe One").signature
    assert "\n" not in sig and sig.startswith("e|S02E05 ⏎ The One|") and sig != OverlayBadge(key="e", text="S02E05 The One").signature
    assert ServerOverlayEngine._texts(f"episode_info:{sig}\ncfg:episode_info:abc") == "S02E05 ⏎ The One"


def test_a_long_episode_name_gets_smaller_to_stay_off_the_cards_sides():
    info = get_type("episode_info")
    title = ("Everyone Knows What It's Like When Nothing Goes Right, but What Do I Do When That Happens? "
             "Why, It's Obvious! I Run and Scream My Head Off!")
    opts = {**info.default_options(), "number": "words_date", "name": "above"}
    badge = info.resolve(_ctx(season=1, episode=1, episode_title=title, release_date="2026-10-07"), opts, {})
    number = "Season 1 · Episode 1 · Oct 7, 2026"
    assert _shown(badge).endswith(f"]\n{number}") and badge.signature.endswith("|fit=35")
    card = Image.new("RGB", (1920, 1080), (90, 90, 90))
    boxed = normalize_placement({"horizontal_align": "center", "horizontal_offset": 0, "vertical_align": "bottom", "vertical_offset": 30,
                                 "back_color": "#000000FF", "back_padding": 20, "font_color": "#FFFFFFFF", "font_size": 52}, canvas=CANVAS_CARD)
    wider_font = {**boxed, "font": "LiberationSans-Regular", "font_size": 70}
    for placement in (boxed, {**boxed, "back_enabled": False}, wider_font, {**boxed, "horizontal_align": "right", "horizontal_offset": 35}):
        _out, (x, _y, w, _h) = render_badge(card, badge, placement, ref_width=1920)
        # 35 px in from both sides, and no smaller than it has to be.
        assert x >= 35 and x + w <= 1920 - 35 and w > 1850 - 30, placement
        unfitted = replace(badge, text=badge.text.replace(TEXT_FIT, "").replace(TEXT_FIT_END, ""))
        assert render_badge(card, unfitted, placement, ref_width=1920)[1][2] > 1850
    # Only the name got smaller: the number's line is as wide as the number drawn alone.
    out, (x, y, w, h) = render_badge(card, badge, boxed, ref_width=1920)
    alone, (x1, y1, w1, h1) = render_badge(card, OverlayBadge(key="e", text=number), boxed, ref_width=1920)
    line = _ink_columns(out, range(y + h - h1 + 20, y + h - 20))
    own = _ink_columns(alone, range(y1 + 20, y1 + h1 - 20))
    assert abs((line[1] - line[0]) - (own[1] - own[0])) <= 4
    # On the number's line the name gets smaller there too, and stays off the sides.
    after = info.resolve(_ctx(season=1, episode=1, episode_title=title, release_date="2026-10-07"), {**opts, "name": "after"}, {})
    _out, (x, _y, w, _h) = render_badge(card, after, boxed, ref_width=1920)
    assert x >= 35 and x + w <= 1920 - 35
    # A name that fits is drawn as it always was.
    short = info.resolve(_ctx(), {**opts, "name": "below"}, {})
    plain = replace(short, text=short.text.replace(TEXT_FIT, "").replace(TEXT_FIT_END, ""))
    assert render_badge(card, short, boxed, ref_width=1920)[0].tobytes() == render_badge(card, plain, boxed, ref_width=1920)[0].tobytes()


def test_the_logs_show_a_badges_whole_text_when_it_holds_a_bar():
    info = get_type("episode_info")
    badge = info.resolve(_ctx(), {**info.default_options(), "name": "after", "separator": "bar"}, {})
    assert badge.plain_text == "S02E05 | The One"
    assert ServerOverlayEngine._texts(f"episode_info:{badge.signature}\ncfg:episode_info:abc") == "S02E05 | The One"
    # With colors, spacing, a server's crop and a stand-in font behind it.
    dressed = replace(badge, back_color="#11223344", font_color="#FFFFFF", gap=20, side_crop=218)
    assert ServerOverlayEngine._texts(f"episode_info:{dressed.signature}|glyphs=1") == "S02E05 | The One"
    # Other badges read as they did: plain text, and an image badge with its file and sizes behind it.
    assert ServerOverlayEngine._texts("rating:tmdb|8.1||\nresolution:4k|4K|#000000|#FFFFFF|4k.png@ab12|120|h=40\ncfg:rating:abc") == "8.1, 4K"
    assert ServerOverlayEngine._texts("") == "—"


def test_a_name_keeps_its_size_when_the_rest_of_the_badge_is_what_is_too_wide():
    info = get_type("episode_info")
    card = Image.new("RGB", (1920, 1080), (90, 90, 90))
    huge = normalize_placement({"horizontal_align": "center", "horizontal_offset": 0, "vertical_align": "bottom", "vertical_offset": 30,
                                "back_enabled": False, "font_size": 150}, canvas=CANVAS_CARD)
    badge = info.resolve(_ctx(episode_title="Pilot", release_date="2026-10-07"), {**info.default_options(), "number": "words_date", "name": "above"}, {})
    plain = replace(badge, text=badge.text.replace(TEXT_FIT, "").replace(TEXT_FIT_END, ""))
    # The number's line runs off the card by itself: a smaller name would not bring the badge in.
    out, (_x, _y, w, _h) = render_badge(card, badge, huge, ref_width=1920)
    assert w > 1920 and out.tobytes() == render_badge(card, plain, huge, ref_width=1920)[0].tobytes()
    # A name with no width at all (invisible characters) is drawn like any other badge.
    unseen = OverlayBadge(key="e", text="W" * 60 + "\n" + TEXT_FIT + chr(0x200B) + TEXT_FIT_END)
    assert render_badge(card, unseen, {**huge, "font_size": 60, "letter_spacing": 0}, ref_width=1920)[1][2] > 1850


def test_a_long_name_stays_inside_a_servers_cropped_view_of_the_card():
    info = get_type("episode_info")
    title = ("Everyone Knows What It's Like When Nothing Goes Right, but What Do I Do When That Happens? "
             "Why, It's Obvious! I Run and Scream My Head Off!")
    badge = info.resolve(_ctx(season=1, episode=1, episode_title=title, release_date="2026-10-07"), {**info.default_options(), "number": "words_date", "name": "above"}, {})
    cropped = replace(badge, side_crop=218)
    assert badge.signature.endswith("|fit=35") and cropped.signature.endswith("|fit=35|crop=218")
    card = Image.new("RGB", (1920, 1080), (90, 90, 90))
    centered = normalize_placement({"horizontal_align": "center", "horizontal_offset": 0, "vertical_align": "bottom", "vertical_offset": 30,
                                    "back_color": "#000000FF", "back_padding": 20, "font_size": 52}, canvas=CANVAS_CARD)
    inside = 218 + 35                                                             # the cut, and the usual margin inside it
    # 35 px inside the cut on both sides, as small as it has to be and no smaller.
    _out, (x, _y, w, _h) = render_badge(card, cropped, centered, ref_width=1920)
    assert x >= inside and x + w <= 1920 - inside and w > 1920 - 2 * inside - 30
    # Anchored to a side, the badge is pulled in on that side too, and the name fits what is left.
    right = {**centered, "horizontal_align": "right", "horizontal_offset": 35}
    _out, (x, _y, w, _h) = render_badge(card, cropped, right, ref_width=1920)
    assert x >= inside and x + w == pytest.approx(1920 - inside, abs=1) and w > 1920 - 2 * inside - 30


def test_a_badge_is_pulled_inside_a_servers_cropped_view_of_the_card():
    card = Image.new("RGB", (1920, 1080), (90, 90, 90))
    corner = normalize_placement({"horizontal_align": "right", "horizontal_offset": 35, "vertical_align": "bottom", "vertical_offset": 30,
                                  "back_color": "#000000FF"}, canvas=CANVAS_CARD)
    badge = OverlayBadge(key="e", text="S02E05")
    cropped = replace(badge, side_crop=218)
    assert "|crop" not in badge.signature and cropped.signature.endswith("|crop=218")   # a badge that moved is a badge drawn again
    _out, (x0, y0, w0, h0) = render_badge(card, badge, corner, ref_width=1920)
    out, (x, y, w, h) = render_badge(card, cropped, corner, ref_width=1920)
    # Where the whole card shows the badge stays put; where the sides are cut it sits 35 px inside the cut.
    assert x0 + w0 == 1920 - 35 and x + w == 1920 - 218 - 35 and (y, w, h) == (y0, w0, h0)
    assert _ink_columns(out, range(y, y + h))[1] <= 1920 - 218 - 35
    _out, (x, _y, w, _h) = render_badge(card, cropped, {**corner, "horizontal_align": "left"}, ref_width=1920)
    assert x == 218 + 35
    # A badge already inside stays where it was put: no second step in.
    _out, (x, _y, w, _h) = render_badge(card, cropped, {**corner, "horizontal_offset": 400}, ref_width=1920)
    assert x + w == 1920 - 400
    _out, (x, _y, w, _h) = render_badge(card, cropped, {**corner, "horizontal_align": "center", "horizontal_offset": 0}, ref_width=1920)
    assert x + w / 2 == pytest.approx(960, abs=1)
    # Dragged off to one side while centered, it comes back in as well.
    _out, (x, _y, w, _h) = render_badge(card, cropped, {**corner, "horizontal_align": "center", "horizontal_offset": 800}, ref_width=1920)
    assert x + w == 1920 - 218 - 35
    # Too wide for what is shown (and with nothing to shrink): centered, so both sides lose the same.
    wide = replace(cropped, text="W" * 70)
    _out, (x, _y, w, _h) = render_badge(card, wide, corner, ref_width=1920)
    assert w > 1920 - 2 * (218 + 35) and x + w / 2 == pytest.approx(960, abs=1)


def test_cards_on_a_server_that_crops_them_fit_a_long_name_inside_the_crop(test_db, isolated_overlay_files):
    info = get_type("episode_info")
    middle = {**info.card_placement(), "horizontal_align": "center", "horizontal_offset": 0}
    cfg = _config({"episode_info": [_card("episode_info", options={**info.default_options(), "name": "after"}, placement=middle)]})
    client = CardClient()
    for episode in client.episodes["2"]:
        episode.title = "The One Where It Rains"
    client.episodes["2"][0].title = ("Everyone Knows What It's Like When Nothing Goes Right, but What Do I Do When That Happens? "
                                     "Why, It's Obvious! I Run and Scream My Head Off!")
    engine = _engine(test_db, client, FakeMetadata({}), cfg)
    assert engine.run()["applied"] == 3
    engine.flush()
    assert all(entry["sig"].split("\n")[0].endswith("|fit=35") for entry in _state_items(test_db).values())
    # A Jellyfin server shows the middle of a card only. The long name is drawn again to fit inside
    # that; the short ones, in the middle of the card, come out the same and are not uploaded again.
    client.card_crop = JellyfinClient.card_crop
    uploaded = len(client.uploads)
    engine = _engine(test_db, client, FakeMetadata({}), cfg)
    stats = engine.run()
    engine.flush()
    assert (stats["refreshed"], stats["current"]) == (1, 2) and [iid for iid, _raw in client.uploads[uploaded:]] == ["201"]
    assert all(entry["sig"].split("\n")[0].endswith("|fit=35|crop=218") for entry in _state_items(test_db).values())
    assert JellyfinClient.card_crop == 218 and PlexClient.card_crop == 0
    # Anchored to a corner instead, every card moves in on that server: all three go up again.
    corner = _config({"episode_info": [_card("episode_info", options={**info.default_options(), "name": "after"})]})
    plex_first = CardClient()
    first = _engine(test_db, plex_first, FakeMetadata({}), corner)
    first.run(mode="rebuild")
    first.flush()
    plex_first.card_crop = JellyfinClient.card_crop
    assert _engine(test_db, plex_first, FakeMetadata({}), corner).run()["refreshed"] == 3


def test_a_card_overlay_that_is_not_kept_in_the_crop_stays_where_it_was_put(test_db, isolated_overlay_files):
    info = get_type("episode_info")

    def corner(**over):
        return _config({"episode_info": [_card("episode_info", options={**info.default_options(), "name": "after"}, **over)]})

    def first_lines():
        return [entry["sig"].split("\n")[0] for entry in _state_items(test_db).values()]

    # On a server that shows the whole card: this is what "where it was put" looks like.
    whole = CardClient()
    engine = _engine(test_db, whole, FakeMetadata({}), corner())
    assert engine.run()["applied"] == 3
    engine.flush()
    as_put = {iid: raw for iid, raw in whole.uploads}
    assert len(as_put) == 3 and all(line.endswith("|fit=35") for line in first_lines())
    # The same cards on a server that crops them, by an overlay that says to leave its badges: nothing moves, nothing goes up.
    whole.card_crop = JellyfinClient.card_crop
    uploaded = len(whole.uploads)
    engine = _engine(test_db, whole, FakeMetadata({}), corner(keep_in_crop=False))
    assert engine.run()["current"] == 3 and len(whole.uploads) == uploaded
    engine.flush()
    assert all(line.endswith("|fit=35") for line in first_lines())
    # Ticked again, every card moves in and is uploaded again; unticked once more, each is back to the picture it had.
    engine = _engine(test_db, whole, FakeMetadata({}), corner())
    assert engine.run()["refreshed"] == 3
    engine.flush()
    moved = dict(whole.uploads[uploaded:])
    assert all(line.endswith("|fit=35|crop=218") for line in first_lines()) and all(moved[iid] != as_put[iid] for iid in as_put)
    uploaded = len(whole.uploads)
    engine = _engine(test_db, whole, FakeMetadata({}), corner(keep_in_crop=False))
    assert engine.run()["refreshed"] == 3
    engine.flush()
    assert dict(whole.uploads[uploaded:]) == as_put and all(line.endswith("|fit=35") for line in first_lines())


def test_a_card_is_measured_in_its_own_space():
    placement = normalize_placement({"horizontal_align": "right", "horizontal_offset": 40, "vertical_align": "bottom", "vertical_offset": 30,
                                     "back_min_width": 300, "back_max_width": 300}, canvas=CANVAS_CARD)
    badge = OverlayBadge(key="e", text="S02E05")
    _full, (x, y, w, h) = render_badge(Image.new("RGB", (1920, 1080), (90, 90, 90)), badge, placement, ref_width=1920)
    assert w == pytest.approx(300, abs=2) and x == pytest.approx(1920 - 40 - 300, abs=2) and y == pytest.approx(1080 - 30 - h, abs=2)
    assert measure_badge(badge, placement)[0] == 1000 - 40 - 300              # the same placement on a poster
    # Drawn on a card half the reference size, the badge is half as big and reports the same rect.
    _out, rect = render_badge(Image.new("RGB", (960, 540), (90, 90, 90)), badge, placement, ref_width=1920)
    assert rect[2] == pytest.approx(300, abs=2) and rect[0] == pytest.approx(x, abs=2) and rect[1] == pytest.approx(y, abs=2)


def test_a_card_is_cropped_to_16_9_and_kept_between_two_widths():
    base = ServerOverlayEngine.card_base
    assert base(Image.new("RGB", (640, 480))).size == (1280, 720)       # small and 4:3: cropped, then brought up to the smallest width
    assert base(Image.new("RGB", (3840, 2160))).size == (1920, 1080)
    assert base(Image.new("RGB", (1600, 900))).size == (1600, 900)      # already a card: left as it is
    assert base(Image.new("RGB", (1440, 1080))).size == (1440, 810)
    # The crop keeps the middle: a red band across the middle of a tall picture survives it.
    tall = Image.new("RGB", (1600, 1600), (0, 0, 0))
    tall.paste((255, 0, 0), (0, 700, 1600, 900))
    assert base(tall).getpixel((800, 450))[0] > 200
    info = get_type("episode_info")
    data, sha = ServerOverlayEngine._compose_bytes(_card_bytes((2000, 1500)), [(info, OverlayBadge(key="e", text="S01E01"), info.card_placement())], CANVAS_CARD)
    with Image.open(io.BytesIO(data)) as img:
        assert img.size == (1920, 1080) and hashlib.sha1(data).hexdigest() == sha


# ── the engine ───────────────────────────────────────────────────────────────

def _is_card(raw):
    with Image.open(io.BytesIO(raw)) as img:
        return img.size[0] * 9 == img.size[1] * 16


def test_a_card_overlay_badges_every_episode_on_the_servers_own_card(test_db, isolated_overlay_files):
    client = CardClient()
    cfg = _config({"episode_info": [_card("episode_info")]})
    assert cfg["badge_server_posters"] is False and cfg["badge_server_cards"] is True   # posters and cards each have their own switch
    engine = _engine(test_db, client, FakeMetadata({}), cfg)
    stats = engine.run()
    engine.flush()
    assert stats["applied"] == 3 and stats["server_sourced"] == 3 and stats["failed"] == 0 and stats["by_state"] == {"EPISODE": 3}
    assert sorted(iid for iid, _raw in client.uploads) == ["201", "202", "203"] and all(_is_card(raw) for _iid, raw in client.uploads)
    state = _state_items(test_db)
    assert sorted(state) == ["srv|201", "srv|202", "srv|203"]
    entry = state["srv|201"]
    assert (entry["item_type"], entry["library"], entry["title"], entry["source_path"]) == ("episode", "2", "Live (2020) · S01E01", "server:metadata://card/201")
    assert entry["sig"].startswith("episode_info:episode|S01E01||") and entry["composite_sha1"] == hashlib.sha1(client.uploads[0][1]).hexdigest()

    # Nothing changed: no upload, no card fetched again.
    client.uploads.clear(); client.fetches.clear()
    again = _engine(test_db, client, FakeMetadata({}), cfg)
    assert again.run()["current"] == 3 and client.uploads == [] and client.fetches == []
    # A changed wording draws every card again, on the card recorded for it.
    worded = _config({"episode_info": [_card("episode_info", options={"number": "e00", "specials": False})]})
    redo = _engine(test_db, client, FakeMetadata({}), worded)
    stats = redo.run()
    redo.flush()
    assert stats["refreshed"] == 2 and stats["restored"] == 1          # the special is no longer badged: its own card is back
    assert ("201", "metadata://card/201") in client.fetches and client.resets == [("203", "metadata://card/203")]
    assert sorted(_state_items(test_db)) == ["srv|201", "srv|202"]


def test_poster_overlays_and_card_overlays_of_one_type_stay_apart(test_db, isolated_overlay_files):
    client = CardClient()
    client.items["2"][0].ratings = {"audience": 9.5}                  # the show "Live"; its episodes carry 8.2, 5.0 and none
    cfg = _config({"rating": [{"name": "Posters", "options": {"fallback_tmdb": False}}, _card("rating", options={**get_type("rating").default_options(), "decimals": 0})]})
    engine = _engine(test_db, client, FakeMetadata({}), cfg, sources=_sources(isolated_overlay_files, 20))
    stats = engine.run()
    engine.flush()
    state = _state_items(test_db)
    assert sorted(state) == ["srv|20", "srv|201", "srv|202"] and stats["no_badge"] >= 1   # the special has no score
    assert "|9.5|" in state["srv|20"]["sig"] and "|8|" in state["srv|201"]["sig"] and "|5|" in state["srv|202"]["sig"]
    assert state["srv|20"]["item_type"] == "show" and not state["srv|20"]["source_path"].startswith("server:")
    by_item = dict(client.uploads)
    assert not _is_card(by_item["20"]) and _is_card(by_item["201"])
    assert engine.badges_cards() and engine.badges_cards("srv", "2") and not _engine(test_db, client, FakeMetadata({}), _config({"rating": [{"name": "Posters"}]})).badges_cards()


def test_episodes_are_listed_only_where_a_card_overlay_covers_the_library(test_db, isolated_overlay_files):
    client = CardClient()
    posters_only = _config({"rating": [{"name": "Posters"}]})
    _engine(test_db, client, FakeMetadata({}), posters_only).run()
    assert client.episode_listings == 0
    elsewhere = _config({"episode_info": [_card("episode_info", all_libraries=False, libraries=["srv:9"])]})
    _engine(test_db, client, FakeMetadata({}), elsewhere).run()
    assert client.episode_listings == 0 and client.uploads == []
    here = _config({"episode_info": [_card("episode_info", all_libraries=False, libraries=["srv:2"])]})
    assert _engine(test_db, client, FakeMetadata({}), here).run()["applied"] == 3 and client.episode_listings == 1


def test_an_episode_with_no_card_of_the_servers_own_is_left_alone(test_db, isolated_overlay_files):
    client = CardClient()
    client.own.pop("202")
    client.episodes["2"].append(_episode(299, 1, 9, show="77"))        # an episode of a show the library does not list
    engine = _engine(test_db, client, FakeMetadata({}), _config({"episode_info": [_card("episode_info")]}))
    stats = engine.run()
    engine.flush()
    assert stats["applied"] == 2 and stats["no_poster"] == 1 and sorted(_state_items(test_db)) == ["srv|201", "srv|203"]


FRAME, STILL = "media://5/abc.bundle/Contents/Thumbnails/thumb1.jpg", "metadata://still/201"


class FrameClient(CardClient):
    """A server that, like Plex, lists a frame from the video for an episode no provider has a
    still of. The frame is an image of its own only when asked for, for an item with nothing else."""

    def is_video_frame(self, ref):
        return str(ref).startswith("media://")

    def server_poster(self, item, ref="", frame=False):
        self.fetches.append((item.item_id, ref))
        listed = self.own.get(item.item_id) or {}
        own = {key: raw for key, raw in listed.items() if not self.is_video_frame(key)} or (listed if frame else {})
        if not own:
            return None
        key = ref if ref in own else next(iter(own))
        return key, own[key]


def test_a_frame_from_the_video_is_badged_and_every_run_looks_for_a_still(test_db, isolated_overlay_files):
    frame, still = _card_bytes(color=(10, 10, 10)), _card_bytes(color=(200, 200, 200))
    client = FrameClient()
    client.own["201"] = {FRAME: frame}
    cfg = _config({"episode_info": [_card("episode_info")]})
    assert cfg["badge_video_frames"] is True                 # frames are badged unless switched off
    engine = _engine(test_db, client, FakeMetadata({}), cfg)
    stats = engine.run()
    engine.flush()
    assert stats["applied"] == 3 and stats["no_poster"] == 0
    state = _state_items(test_db)["srv|201"]
    assert state["source_path"] == f"server:{FRAME}" and state["source_sha1"] == hashlib.sha1(frame).hexdigest()

    # Nothing new: the server is asked once for a card of its own, and no image is read or sent.
    client.fetches.clear()
    again = _engine(test_db, client, FakeMetadata({}), cfg)
    assert again.run()["current"] == 3 and len(client.uploads) == 3 and client.fetches == [("201", "")]
    # Edited settings: the badge is drawn again on the same frame.
    edited = _config({"episode_info": [_card("episode_info", options={**get_type("episode_info").default_options(), "number": "0x00"})]})
    redo = _engine(test_db, client, FakeMetadata({}), edited)
    assert redo.run()["refreshed"] == 3
    redo.flush()
    assert _state_items(test_db)["srv|201"]["source_path"] == f"server:{FRAME}" and client.resets == []

    # The still arrives: the badge moves to it, in a dry run only in words.
    client.own["201"] = {STILL: still, FRAME: frame}
    sent = len(client.uploads)
    assert _engine(test_db, client, FakeMetadata({}), edited).run(dry_run=True)["refreshed"] == 1 and len(client.uploads) == sent
    later = _engine(test_db, client, FakeMetadata({}), edited)
    stats = later.run()
    later.flush()
    assert (stats["refreshed"], stats["current"], stats["restored"]) == (1, 2, 0) and [iid for iid, _raw in client.uploads[sent:]] == ["201"]
    state = _state_items(test_db)["srv|201"]
    assert state["source_path"] == f"server:{STILL}" and state["source_sha1"] == hashlib.sha1(still).hexdigest() and client.resets == []


def test_switching_frames_off_gives_the_frame_back(test_db, isolated_overlay_files):
    client = FrameClient()
    client.own["201"] = {FRAME: _card_bytes(color=(10, 10, 10))}
    first = _engine(test_db, client, FakeMetadata({}), _config({"episode_info": [_card("episode_info")]}))
    assert first.run()["applied"] == 3
    first.flush()
    off = _engine(test_db, client, FakeMetadata({}), _config({"episode_info": [_card("episode_info")]}, badge_video_frames=False))
    stats = off.run()
    off.flush()
    assert (stats["restored"], stats["current"]) == (1, 2) and client.resets == [("201", FRAME)]
    assert sorted(_state_items(test_db)) == ["srv|202", "srv|203"]


def test_only_an_episode_is_ever_badged_on_a_frame(test_db, isolated_overlay_files):
    """A movie Plex has no poster for shows a frame too: that is no poster to badge."""
    client = FrameClient()
    client.own["10"] = {FRAME: _card_bytes(color=(10, 10, 10))}
    cfg = _config({"rating": [{"name": "Posters", "options": {"fallback_tmdb": False}}]}, badge_server_posters=True)
    client.items["1"][0].ratings["audience"] = 8.0
    engine = _engine(test_db, client, FakeMetadata({}), cfg)
    engine.run()
    assert "10" not in [iid for iid, _raw in client.uploads] and ("10", "") in client.fetches


def test_video_frames_are_badged_unless_switched_off():
    assert normalize_config({})["badge_video_frames"] is True
    assert normalize_config({"badge_video_frames": False})["badge_video_frames"] is False
    assert normalize_config({"badge_video_frames": "false"})["badge_video_frames"] is False
    assert normalize_config({"badge_video_frames": "nope"})["badge_video_frames"] is True


def test_with_frames_off_an_episode_with_only_a_frame_waits_for_a_still(test_db, isolated_overlay_files):
    client = FrameClient()
    client.own["201"] = {FRAME: _card_bytes(color=(10, 10, 10))}
    cfg = _config({"episode_info": [_card("episode_info")]}, badge_video_frames=False)
    engine = _engine(test_db, client, FakeMetadata({}), cfg)
    stats = engine.run()
    engine.flush()
    assert stats["applied"] == 2 and stats["no_poster"] == 1 and sorted(_state_items(test_db)) == ["srv|202", "srv|203"]
    # The still arrives: the next run badges the episode on it.
    client.own["201"] = {STILL: _card_bytes(color=(200, 200, 200)), FRAME: client.own["201"][FRAME]}
    later = _engine(test_db, client, FakeMetadata({}), cfg)
    assert later.run()["applied"] == 1
    later.flush()
    assert _state_items(test_db)["srv|201"]["source_path"] == f"server:{STILL}"


def test_with_frames_off_a_badge_drawn_on_a_frame_moves_to_the_still_or_gives_the_frame_back(test_db, isolated_overlay_files):
    frame, still = _card_bytes(color=(10, 10, 10)), _card_bytes(color=(200, 200, 200))
    cfg = _config({"episode_info": [_card("episode_info")]}, badge_video_frames=False)
    before = CardClient()                                    # a server whose frames were badged like any card
    before.own["201"], before.own["202"] = {FRAME: frame}, {FRAME: frame}
    first = _engine(test_db, before, FakeMetadata({}), cfg)
    assert first.run()["applied"] == 3
    first.flush()
    assert _state_items(test_db)["srv|201"]["source_path"] == f"server:{FRAME}"

    client = FrameClient()
    client.own["201"], client.own["202"] = {FRAME: frame}, {STILL: still, FRAME: frame}   # a still has arrived for 202 only
    dry = _engine(test_db, client, FakeMetadata({}), cfg)
    stats = dry.run(dry_run=True)
    assert (stats["restored"], stats["refreshed"], stats["current"]) == (1, 1, 1) and client.uploads == [] and client.resets == []

    engine = _engine(test_db, client, FakeMetadata({}), cfg)
    stats = engine.run()
    engine.flush()
    assert (stats["restored"], stats["refreshed"], stats["current"], stats["failed"]) == (1, 1, 1, 0)
    assert client.resets == [("201", FRAME)] and [iid for iid, _raw in client.uploads] == ["202"]   # the frame is shown again; 202 is redrawn
    state = _state_items(test_db)
    assert sorted(state) == ["srv|202", "srv|203"]
    assert state["srv|202"]["source_path"] == f"server:{STILL}" and state["srv|202"]["source_sha1"] == hashlib.sha1(still).hexdigest()
    # From here on the frame-only episode is left alone, and nothing else moves.
    again = _engine(test_db, client, FakeMetadata({}), cfg)
    stats = again.run()
    assert (stats["no_poster"], stats["current"], stats["restored"]) == (1, 2, 0) and len(client.uploads) == 1



def _days_ago(days):
    return (TODAY - timedelta(days=days)).isoformat()


def _frame_show(test_db, *, aired, cfg=None):
    """A server whose episode 201 aired `aired` days ago and has only a frame, badged on it by a first run."""
    client = FrameClient()
    client.episodes["2"][0].release_date = None if aired is None else _days_ago(aired)
    client.own["201"] = {FRAME: _card_bytes(color=(10, 10, 10))}
    cfg = cfg or _config({"episode_info": [_card("episode_info")]})
    first = _engine(test_db, client, FakeMetadata({}), cfg)
    assert first.run()["applied"] == 3
    first.flush()
    client.fetches.clear()
    return client, cfg


def _last_asked(test_db, days=None):
    """The day episode 201's record says its server was last asked; with `days`, set to that long ago."""
    row = test_db.query(OverlayItem).filter_by(instance="srv", item_id="201").one()
    if days is not None:
        row.frame_asked = _days_ago(days)
        test_db.commit()
    test_db.refresh(row)
    return row.frame_asked


def _run(test_db, client, cfg, **kwargs):
    engine = _engine(test_db, client, FakeMetadata({}), cfg)
    stats = engine.run(**kwargs)
    engine.flush()
    return stats


@pytest.mark.parametrize("aired, asked_again", [(None, True), (-3, True), (10, True), (30, True), (31, False), (400, False)])
def test_an_episode_on_a_frame_is_asked_for_a_still_at_every_run_only_while_it_is_new(test_db, isolated_overlay_files, aired, asked_again):
    client, cfg = _frame_show(test_db, aired=aired)
    assert _last_asked(test_db) == _days_ago(0)             # badging it on the frame was an ask: a frame was all the server had

    assert _run(test_db, client, cfg)["current"] == 3
    assert client.fetches == ([("201", "")] if asked_again else [])


@pytest.mark.parametrize("days, asked_again", [(1, False), (6, False), (7, True), (60, True), (-2, True)])
def test_an_older_episode_on_a_frame_is_asked_for_a_still_once_a_week(test_db, isolated_overlay_files, days, asked_again):
    client, cfg = _frame_show(test_db, aired=400)
    _last_asked(test_db, days)

    assert _run(test_db, client, cfg)["current"] == 3
    assert client.fetches == ([("201", "")] if asked_again else [])
    assert _last_asked(test_db) == _days_ago(0 if asked_again else days)   # an ask is remembered, and a run that does not ask leaves the day alone


def test_an_older_episodes_badge_moves_to_the_still_at_its_weekly_ask(test_db, isolated_overlay_files):
    still = _card_bytes(color=(200, 200, 200))
    client, cfg = _frame_show(test_db, aired=400)
    client.own["201"] = {STILL: still, FRAME: client.own["201"][FRAME]}

    assert _run(test_db, client, cfg)["current"] == 3 and client.fetches == []       # asked today already: the still waits
    _last_asked(test_db, 7)
    assert _run(test_db, client, cfg, dry_run=True)["refreshed"] == 1 and _last_asked(test_db) == _days_ago(7)   # a dry run asks and remembers nothing
    stats = _run(test_db, client, cfg)
    assert (stats["refreshed"], stats["current"]) == (1, 2)
    assert _state_items(test_db)["srv|201"]["source_path"] == f"server:{STILL}" and _last_asked(test_db) is None


def test_an_older_episode_badged_before_the_day_was_kept_is_asked_at_the_next_run(test_db, isolated_overlay_files):
    client, cfg = _frame_show(test_db, aired=400)
    test_db.query(OverlayItem).filter_by(instance="srv", item_id="201").update({"frame_asked": None})
    test_db.commit()

    assert _run(test_db, client, cfg)["current"] == 3
    assert client.fetches == [("201", "")] and _last_asked(test_db) == _days_ago(0)


def test_a_still_that_could_not_be_sent_is_asked_for_again_at_the_next_run(test_db, isolated_overlay_files, monkeypatch):
    client, cfg = _frame_show(test_db, aired=400)
    _last_asked(test_db, 8)
    client.own["201"] = {STILL: _card_bytes(color=(200, 200, 200)), FRAME: client.own["201"][FRAME]}
    monkeypatch.setattr(ServerOverlayEngine, "_upload_bytes", lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("server away")))

    assert _run(test_db, client, cfg)["failed"] == 1
    assert _last_asked(test_db) == _days_ago(8) and _state_items(test_db)["srv|201"]["source_path"] == f"server:{FRAME}"


def test_an_ask_that_finds_nothing_is_not_remembered_by_a_dry_run(test_db, isolated_overlay_files):
    client, cfg = _frame_show(test_db, aired=400)
    _last_asked(test_db, 9)

    assert _run(test_db, client, cfg, dry_run=True)["current"] == 3
    assert client.fetches == [("201", "")] and _last_asked(test_db) == _days_ago(9)


def test_edited_settings_redraw_an_older_episode_on_whatever_the_server_has_now(test_db, isolated_overlay_files):
    still = _card_bytes(color=(200, 200, 200))
    client, cfg = _frame_show(test_db, aired=400)
    _last_asked(test_db, 3)
    edited = _config({"episode_info": [_card("episode_info", options={**get_type("episode_info").default_options(), "number": "0x00"})]})

    assert _run(test_db, client, edited)["refreshed"] == 3                           # still only the frame: drawn on it again
    assert _state_items(test_db)["srv|201"]["source_path"] == f"server:{FRAME}" and _last_asked(test_db) == _days_ago(0)
    _last_asked(test_db, 3)
    client.own["201"] = {STILL: still, FRAME: client.own["201"][FRAME]}
    assert _run(test_db, client, cfg)["refreshed"] == 3                              # not its week yet, but a redraw reads the server's list
    assert _state_items(test_db)["srv|201"]["source_path"] == f"server:{STILL}" and _last_asked(test_db) is None


def test_switching_frames_off_asks_about_an_older_episode_at_once(test_db, isolated_overlay_files):
    client, cfg = _frame_show(test_db, aired=400)                                    # asked today
    off = _config({"episode_info": [_card("episode_info")]}, badge_video_frames=False)

    stats = _run(test_db, client, off)

    assert client.fetches[0] == ("201", "") and (stats["restored"], stats["current"]) == (1, 2)
    assert client.resets == [("201", FRAME)] and sorted(_state_items(test_db)) == ["srv|202", "srv|203"]


def _of(client, item):
    """A listed item as the uploader holds it: with the client it came from."""
    return replace(item, client=client)


def test_a_webhooks_title_gets_the_badges_a_run_would_give_what_has_no_file(test_db, isolated_overlay_files):
    client = CardClient()
    client.instance_name = "srv"
    client.own["20"] = {"prov://pick": _card_bytes(size=(1000, 1500))}
    show = _of(client, client.items["2"][0])
    episodes = [(_of(client, e), show) for e in client.episodes["2"]]
    cfg = _config({"episode_info": [_card("episode_info")], "rating": [{"name": "Posters", "options": {"fallback_tmdb": False}}]}, badge_server_posters=True)
    client.items["2"][0].ratings = show.ratings = {"audience": 9.5}

    # A card file went up for S01E02: that episode is the upload's, the others are badged on the server's card.
    card = isolated_overlay_files / "S01E02.jpg"
    card.write_bytes(_card_bytes())
    engine = _engine(test_db, client, FakeMetadata({}), cfg, sources={("srv", "202"): str(card)})
    counts = engine.badge_on_server([(show, None), *episodes])
    assert counts == {"posters": 1, "cards": 2, "failed": 0}
    assert sorted(iid for iid, _raw in client.uploads) == ["20", "201", "203"] and sorted(_state_items(test_db)) == ["srv|20", "srv|201", "srv|203"]
    # Again: everything is current, nothing goes up.
    assert _engine(test_db, client, FakeMetadata({}), cfg, sources={("srv", "202"): str(card)}).badge_on_server([(show, None), *episodes]) == {"posters": 0, "cards": 0, "failed": 0}
    assert len(client.uploads) == 3
    # Each kind follows its own option, and a library overlays do not cover is left alone.
    cards_only = _config({"episode_info": [_card("episode_info")], "rating": [{"name": "Posters", "options": {"fallback_tmdb": False}}]})
    other = CardClient()
    other.instance_name = "srv"
    other.own["20"] = client.own["20"]
    show2 = _of(other, other.items["2"][0])
    show2.ratings = {"audience": 9.5}
    eps2 = [(_of(other, e), show2) for e in other.episodes["2"]]
    for row in test_db.query(OverlayItem):
        test_db.delete(row)
    test_db.commit()
    assert _engine(test_db, other, FakeMetadata({}), cards_only).badge_on_server([(show2, None), *eps2]) == {"posters": 0, "cards": 3, "failed": 0}
    off = normalize_config({"enabled": True, "types": {"episode_info": {"enabled": True, "overlays": [_card("episode_info")]}}})
    assert _engine(test_db, other, FakeMetadata({}), off).badge_on_server([(show2, None), *eps2]) == {"posters": 0, "cards": 0, "failed": 0}


def test_a_dry_look_at_a_title_counts_what_would_be_badged_and_changes_nothing(test_db, isolated_overlay_files):
    client = CardClient()
    client.instance_name = "srv"
    client.own["20"] = {"prov://pick": _card_bytes(size=(1000, 1500))}
    show = _of(client, client.items["2"][0])
    episodes = [(_of(client, e), show) for e in client.episodes["2"]]
    cfg = _config({"episode_info": [_card("episode_info")], "rating": [{"name": "Posters", "options": {"fallback_tmdb": False}}]}, badge_server_posters=True)
    client.items["2"][0].ratings = show.ratings = {"audience": 9.5}

    assert _engine(test_db, client, FakeMetadata({}), cfg).badge_on_server([(show, None), *episodes], dry_run=True) == {"posters": 1, "cards": 3, "failed": 0}
    assert client.uploads == [] and not _state_items(test_db)
    # The real look then badges exactly those.
    assert _engine(test_db, client, FakeMetadata({}), cfg).badge_on_server([(show, None), *episodes]) == {"posters": 1, "cards": 3, "failed": 0}
    assert len(client.uploads) == 4


def test_a_dry_look_at_a_title_is_summed_up_as_a_dry_run(test_db, isolated_overlay_files, monkeypatch):
    client = CardClient()
    client.instance_name = "srv"
    client.own["20"] = {"prov://pick": _card_bytes(size=(1000, 1500))}
    show = _of(client, client.items["2"][0])
    show.ratings = {"audience": 9.5}
    cfg = _config({"rating": [{"name": "Posters", "options": {"fallback_tmdb": False}}]}, badge_server_posters=True)
    said = []
    monkeypatch.setattr("services.overlays.server.log_info", lambda _tag, message, **_kwargs: said.append(message))

    engine = _engine(test_db, client, FakeMetadata({}), cfg)
    engine.badge_on_server([(show, None)], dry_run=True)
    engine.log_summary()

    assert [line for line in said if line.startswith("Overlays")] == [
        "Overlays (dry run): 1 to apply, 0 to refresh, 0 to restore to the clean poster, 0 already current; "
        "0 item(s) with no badge by rule, 0 without TMDB data, 0 without a poster to badge, 0 failed"
    ]


def test_a_second_look_at_a_title_in_one_job_counts_each_item_once(test_db, isolated_overlay_files, monkeypatch):
    """A webhook job that waited for a server looks at its title again. What the first look badged is found
    as it was left, so it is not counted a second time; what is new in the second look is counted."""
    client = CardClient()
    client.instance_name = "srv"
    client.own["20"] = {"prov://pick": _card_bytes(size=(1000, 1500))}
    show = _of(client, client.items["2"][0])
    episodes = [(_of(client, e), show) for e in client.episodes["2"]]
    cfg = _config({"episode_info": [_card("episode_info")], "rating": [{"name": "Posters", "options": {"fallback_tmdb": False}}]}, badge_server_posters=True)
    client.items["2"][0].ratings = show.ratings = {"audience": 9.5}
    said = []
    monkeypatch.setattr("services.overlays.server.log_info", lambda _tag, message, **_kwargs: said.append(message))
    engine = _engine(test_db, client, FakeMetadata({}), cfg)

    assert engine.badge_on_server([(show, None), *episodes[:2]]) == {"posters": 1, "cards": 2, "failed": 0}
    states = dict(engine.stats["by_state"])
    assert engine.badge_on_server([(show, None), *episodes]) == {"posters": 0, "cards": 1, "failed": 0}
    engine.log_summary()

    assert len(client.uploads) == 4
    assert (engine.stats["applied"], engine.stats["current"]) == (4, 0)
    assert sum(engine.stats["by_state"].values()) == sum(states.values()) + 1  # the third episode's one badge
    assert [line for line in said if line.startswith("Overlays")] == [
        "Overlays: 4 applied, 0 refreshed, 0 restored to the clean poster, 0 already current; "
        "0 item(s) with no badge by rule, 0 without TMDB data, 0 without a poster to badge or a card to badge, 0 failed"
    ]


def test_what_a_job_finds_already_badged_is_counted_once_however_often_it_looks(test_db, isolated_overlay_files):
    client = CardClient()
    client.instance_name = "srv"
    client.own["20"] = {"prov://pick": _card_bytes(size=(1000, 1500))}
    show = _of(client, client.items["2"][0])
    show.ratings = {"audience": 9.5}
    cfg = _config({"rating": [{"name": "Posters", "options": {"fallback_tmdb": False}}]}, badge_server_posters=True)
    _engine(test_db, client, FakeMetadata({}), cfg).badge_on_server([(show, None)])  # an earlier job badged it

    engine = _engine(test_db, client, FakeMetadata({}), cfg)
    engine.badge_on_server([(show, None)])
    states = dict(engine.stats["by_state"])
    engine.badge_on_server([(show, None)])

    assert (engine.stats["applied"], engine.stats["current"]) == (0, 1)
    assert engine.stats["by_state"] == states and sum(states.values()) == 1


def test_a_second_look_that_can_now_badge_an_item_counts_that(test_db, isolated_overlay_files):
    """The first look found no poster on the server to badge; by the second the server has one."""
    client = CardClient()
    client.instance_name = "srv"
    show = _of(client, client.items["2"][0])
    show.ratings = {"audience": 9.5}
    cfg = _config({"rating": [{"name": "Posters", "options": {"fallback_tmdb": False}}]}, badge_server_posters=True)
    engine = _engine(test_db, client, FakeMetadata({}), cfg)

    assert engine.badge_on_server([(show, None)]) == {"posters": 0, "cards": 0, "failed": 0}
    client.own["20"] = {"prov://pick": _card_bytes(size=(1000, 1500))}
    assert engine.badge_on_server([(show, None)]) == {"posters": 1, "cards": 0, "failed": 0}

    assert (engine.stats["applied"], engine.stats["no_poster"]) == (1, 1)
    assert sum(engine.stats["by_state"].values()) == 1


def test_wants_server_cards_follows_the_option_and_the_card_overlays_libraries(test_db, isolated_overlay_files):
    client = CardClient()
    client.instance_name = "srv"
    show = _of(client, client.items["2"][0])
    assert _engine(test_db, client, FakeMetadata({}), _config({"episode_info": [_card("episode_info")]})).wants_server_cards(show)
    elsewhere = _config({"episode_info": [_card("episode_info", all_libraries=False, libraries=["srv:9"])]})
    assert not _engine(test_db, client, FakeMetadata({}), elsewhere).wants_server_cards(show)
    switched_off = normalize_config({"enabled": True, "types": {"episode_info": {"enabled": True, "overlays": [_card("episode_info")]}}})
    assert not _engine(test_db, client, FakeMetadata({}), switched_off).wants_server_cards(show)


def test_badge_server_cards_is_an_opt_in_setting():
    assert normalize_config({})["badge_server_cards"] is False
    assert normalize_config({"badge_server_cards": True})["badge_server_cards"] is True
    assert normalize_config({"badge_server_cards": "true"})["badge_server_cards"] is True
    assert normalize_config({"badge_server_posters": True})["badge_server_cards"] is False       # the poster switch says nothing about cards


def test_without_the_switch_only_episodes_with_a_card_file_are_badged(test_db, isolated_overlay_files):
    client = CardClient()
    card = isolated_overlay_files / "assets" / "Live (2020)" / "S01E01.jpg"
    card.parent.mkdir(parents=True)
    card.write_bytes(_card_bytes(color=(200, 40, 40)))
    cfg = _config({"episode_info": [_card("episode_info")]}, badge_server_cards=False)
    engine = _engine(test_db, client, FakeMetadata({}), cfg, sources={("srv", "201"): str(card)})
    stats = engine.run()
    engine.flush()
    assert stats["applied"] == 1 and stats["no_poster"] == 2 and stats["server_sourced"] == 0
    assert [iid for iid, _raw in client.uploads] == ["201"] and client.fetches == []          # the server's own cards were never asked for
    assert sorted(_state_items(test_db)) == ["srv|201"]
    # The poster switch does not reach cards.
    posters_on = _config({"episode_info": [_card("episode_info")]}, badge_server_cards=False, badge_server_posters=True)
    assert _engine(test_db, client, FakeMetadata({}), posters_on, sources={("srv", "201"): str(card)}).run()["no_poster"] == 2


def test_switching_it_off_gives_the_servers_own_cards_back(test_db, isolated_overlay_files):
    client = CardClient()
    on = _config({"episode_info": [_card("episode_info")]})
    first = _engine(test_db, client, FakeMetadata({}), on)
    assert first.run()["server_sourced"] == 3
    first.flush()

    off = _config({"episode_info": [_card("episode_info")]}, badge_server_cards=False)
    engine = _engine(test_db, client, FakeMetadata({}), off)
    stats = engine.run()
    engine.flush()
    assert stats["restored"] == 3 and sorted(iid for iid, _ref in client.resets) == ["201", "202", "203"]
    assert _state_items(test_db) == {} and len(client.uploads) == 3
    assert _engine(test_db, client, FakeMetadata({}), off).run()["no_poster"] == 3


class OwnCardClient(CardClient):
    """A Plex where somebody uploaded a card of their own to some episodes."""

    def __init__(self):
        super().__init__()
        self.theirs = {}  # item id → the sha1 of the upload the server shows
        for episode in self.episodes["2"]:
            episode.client = self

    def _key(self, item, sha):
        return f"upload://posters/seasons/{item.season_index}/episodes/{item.index}/{sha}"

    def upload_image(self, item, kind, filepath):
        self.theirs.pop(item.item_id, None)  # an upload of ours becomes the one shown
        return super().upload_image(item, kind, filepath)

    def selected_poster_key(self, item):
        sha = self.theirs.get(item.item_id) or next((hashlib.sha1(raw).hexdigest() for iid, raw in reversed(self.uploads) if iid == item.item_id), "")
        return self._key(item, sha) if sha else f"metadata://card/{item.item_id}"


def test_a_card_overlay_badges_the_servers_own_card_over_somebody_elses(test_db, isolated_overlay_files):
    """Like a poster badged on the server's own poster: an upload on the item is never the base and does not stop the badge."""
    client = OwnCardClient()
    client.theirs["202"] = "feed"
    cfg = _config({"episode_info": [_card("episode_info")]})
    assert _engine(test_db, client, FakeMetadata({}), cfg).run(dry_run=True)["applied"] == 3 and client.uploads == []
    engine = _engine(test_db, client, FakeMetadata({}), cfg)
    stats = engine.run()
    engine.flush()
    assert stats["applied"] == 3 and stats["server_sourced"] == 3 and "own_card" not in stats
    assert sorted(iid for iid, _raw in client.uploads) == ["201", "202", "203"]
    assert _state_items(test_db)["srv|202"]["source_path"] == "server:metadata://card/202"


def test_a_card_uploaded_over_our_badge_is_badged_again(test_db, isolated_overlay_files):
    client = OwnCardClient()
    cfg = _config({"episode_info": [_card("episode_info")]})
    first = _engine(test_db, client, FakeMetadata({}), cfg)
    assert first.run()["applied"] == 3
    first.flush()
    client.theirs["201"] = "feed"
    client.bump_thumb_only("201")

    engine = _engine(test_db, client, FakeMetadata({}), cfg)
    stats = engine.run()
    engine.flush()

    assert stats["refreshed"] == 1 and stats["current"] == 2 and [iid for iid, _raw in client.uploads][-1] == "201"
    assert _state_items(test_db)["srv|201"]["source_path"] == "server:metadata://card/201"
    assert _engine(test_db, client, FakeMetadata({}), cfg).run()["current"] == 3


def _own_card(tmp, name="S01E01.jpg", color=(200, 40, 40), folder="Live (2020)"):
    path = tmp / "assets" / folder / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(_card_bytes(color=color))
    return path


def test_an_episode_with_a_card_file_is_badged_on_that_file(test_db, isolated_overlay_files):
    client = CardClient()
    card = _own_card(isolated_overlay_files)
    cfg = _config({"episode_info": [_card("episode_info")]})
    engine = _engine(test_db, client, FakeMetadata({}), cfg, sources={("srv", "201"): str(card)})
    stats = engine.run()
    engine.flush()
    assert stats["applied"] == 3 and stats["server_sourced"] == 2
    state = _state_items(test_db)
    assert state["srv|201"]["source_path"] == str(card) and state["srv|202"]["source_path"].startswith("server:")
    assert ("201", "") not in client.fetches                             # the server's own card was never asked for
    with Image.open(io.BytesIO(dict(client.uploads)["201"])) as img:
        assert img.convert("RGB").getpixel((img.size[0] // 2, 20))[0] > 150   # the red of the file, not the server's blue
    # Taking the overlay away uploads the clean card file again.
    client.uploads.clear()
    off = _engine(test_db, client, FakeMetadata({}), _config({"rating": [{"name": "Posters"}]}), sources={("srv", "201"): str(card)})
    assert off.run()["restored"] == 3
    assert [raw for iid, raw in client.uploads if iid == "201"] == [card.read_bytes()] and ("201", "") not in client.resets


def test_episode_info_can_leave_out_the_episodes_with_a_posterflow_card(test_db, isolated_overlay_files):
    info = get_type("episode_info")
    assert info.default_options()["own_cards"] is True and info.normalize_options({"own_cards": "false"})["own_cards"] is False
    off = {**info.default_options(), "own_cards": False}
    assert info.resolve(_ctx(has_file=True), off, {}) is None and info.resolve(_ctx(), off, {}).text == "S02E05"
    assert info.resolve(_ctx(has_file=True), info.default_options(), {}).text == "S02E05"

    # A card made with its number on it keeps its other badges: the rating goes on the file, the number only on the server's own cards.
    client = CardClient()
    card = _own_card(isolated_overlay_files)
    cfg = _config({"episode_info": [_card("episode_info", options=off)], "rating": [_card("rating", options={**get_type("rating").default_options(), "fallback_tmdb": False})]})
    engine = _engine(test_db, client, FakeMetadata({}), cfg, sources={("srv", "201"): str(card)})
    engine.run()
    engine.flush()
    state = _state_items(test_db)
    assert state["srv|201"]["source_path"] == str(card) and "episode_info:" not in state["srv|201"]["sig"] and "rating:" in state["srv|201"]["sig"]
    assert "episode_info:" in state["srv|202"]["sig"] and "rating:" in state["srv|202"]["sig"]
    # With nothing else to draw, the card file goes up as it is.
    alone = _engine(test_db, CardClient(), FakeMetadata({}), _config({"episode_info": [_card("episode_info", options=off)]}), sources={("srv", "201"): str(card)})
    assert alone.compose_for_upload("srv", _of(client, client.episodes["2"][0]), str(card), parent=client.items["2"][0]) is None


def test_an_episode_with_no_number_is_still_an_episode(test_db, isolated_overlay_files):
    """Date-named episodes can come with no episode number: they are cards, never season posters."""
    client = CardClient()
    odd = _episode(204, 1, None, title="Episode 07-23", ratings={"audience": 8.0})
    client.episodes["2"].append(odd)
    client.own[odd.item_id] = {f"metadata://card/{odd.item_id}": _card_bytes()}
    ctx = ItemContext.from_server_item(odd, "srv", client.items["2"][0])
    assert (ctx.is_episode, ctx.is_season, ctx.target, ctx.canvas) == (True, False, "episode", CANVAS_CARD)
    assert ServerOverlayEngine._label(ctx).endswith("· Episode 07-23")

    # A poster overlay that also badges seasons leaves it alone, even with the poster switch on.
    posters_only = _config({"rating": [{"name": "Posters", "options": {"fallback_tmdb": False, "apply_to_seasons": True}}]},
                           badge_server_posters=True, badge_server_cards=False)
    engine = _engine(test_db, client, FakeMetadata({}), posters_only, sources=_sources(isolated_overlay_files, 20))
    engine.run()
    engine.flush()
    assert "srv|204" not in _state_items(test_db)

    # A card overlay badges it like any episode; a wording that needs its number draws nothing.
    cards = _config({"rating": [_card("rating", options={"fallback_tmdb": False})], "episode_info": [_card("episode_info")]})
    engine = _engine(test_db, client, FakeMetadata({}), cards, sources=_sources(isolated_overlay_files, 20))
    engine.run()
    engine.flush()
    row = _state_items(test_db)["srv|204"]
    assert row["item_type"] == "episode" and row["sig"].startswith("rating:") and "episode_info:" not in row["sig"]


def test_the_engine_knows_a_card_by_its_upload_record_and_never_from_the_folder(test_db, isolated_overlay_files):
    from models.asset_upload import AssetUploadRecord
    client = CardClient()
    client.server_id = "srv"
    show_poster = _own_card(isolated_overlay_files, "poster.jpg")
    recorded = _own_card(isolated_overlay_files, "S01E01.jpg", folder="Elsewhere (2020)")
    _own_card(isolated_overlay_files, "S01E02.jpg")                       # placed beside the poster, never uploaded
    mixed = _own_card(isolated_overlay_files, "S00E01.jpg")               # once recorded against the show, later sent to its episode
    for path, keys, types in ((show_poster, ["20"], ["shows"]), (recorded, ["201"], ["episodes"]), (mixed, ["20", "203"], ["shows", "episodes"])):
        test_db.add(AssetUploadRecord(file_path=str(path), file_hash="h", uploaded_to_rating_keys=json.dumps(keys),
                                     uploaded_to_library_keys=json.dumps(["srv:2"]), uploaded_media_types=json.dumps(types)))
    test_db.commit()
    engine = ServerOverlayEngine(test_db, _config({"episode_info": [_card("episode_info")]}), metadata=FakeMetadata({}), instances=[INSTANCE],
                                 library_configs=LIBRARIES, client_factory=lambda inst: client)
    show = client.items["2"][0]
    first, second, special = client.episodes["2"]
    assert engine.source_for(client, show) == str(show_poster)           # a card recorded against the show is never its poster
    assert engine.source_for(client, first, show) == str(recorded)       # the card the uploader sent to this episode
    assert engine.source_for(client, second, show) is None               # a card file nobody uploaded is not looked at
    assert engine.source_for(client, special, show) == str(mixed)        # a card is its episode's, whatever else its record names


def test_a_card_uploaded_over_our_badged_card_file_is_drawn_over_like_a_poster(test_db, isolated_overlay_files):
    client = OwnCardClient()
    card = _own_card(isolated_overlay_files)
    cfg = _config({"episode_info": [_card("episode_info")]})
    sources = {("srv", "201"): str(card)}
    first = _engine(test_db, client, FakeMetadata({}), cfg, sources=sources)
    assert first.run()["applied"] == 3
    first.flush()

    client.theirs["201"] = "feed"
    client.bump_thumb_only("201")
    engine = _engine(test_db, client, FakeMetadata({}), cfg, sources=sources)
    stats = engine.run()
    engine.flush()
    assert stats["refreshed"] == 1 and [iid for iid, _raw in client.uploads][-1] == "201"
    assert _state_items(test_db)["srv|201"]["source_path"] == str(card)


def test_a_card_overlay_reads_files_only_from_the_show_libraries_it_covers(test_db, isolated_overlay_files):
    client = CardClient()
    client.media = {"201": [{"resolution": "4k", "path": "/tv/a.mkv"}], "202": [{"resolution": "720", "path": "/tv/b.mkv"}]}
    everywhere = _engine(test_db, client, FakeMetadata({}), _config({"resolution": [_card("resolution")]}))
    everywhere.run()
    everywhere.flush()
    assert client.media_calls == [("library", "2")]                    # set to all libraries, yet a movie library has no episodes: its files are not asked for
    assert _state_items(test_db)["srv|201"]["sig"].startswith("resolution:4k|")
    # Naming another library, it reads nothing here, and the cards it badged get their own back.
    client.media_calls.clear()
    elsewhere = _engine(test_db, client, FakeMetadata({}), _config({"resolution": [_card("resolution", all_libraries=False, libraries=["srv:9"])]}))
    stats = elsewhere.run()
    elsewhere.flush()
    assert client.media_calls == [] and stats["restored"] == 2 and "srv|201" not in _state_items(test_db)


def test_a_card_overlay_reads_the_episodes_own_media(test_db, isolated_overlay_files):
    client = CardClient()
    client.media = {"201": [{"resolution": "4k", "path": "/tv/a.mkv"}], "202": [{"resolution": "720", "path": "/tv/b.mkv"}],
                    "20": [{"resolution": "4k", "path": "/tv/a.mkv"}, {"resolution": "720", "path": "/tv/b.mkv"}]}
    engine = _engine(test_db, client, FakeMetadata({}), _config({"resolution": [_card("resolution")]}))
    engine.run()
    engine.flush()
    state = _state_items(test_db)
    assert client.media_calls.count(("library", "2")) == 1 and all(how == "library" for how, _key in client.media_calls)  # one listing fills the episodes in, as it does the shows
    assert state["srv|201"]["sig"].startswith("resolution:4k|") and state["srv|202"]["sig"].startswith("resolution:720p|") and "srv|203" not in state
    assert "srv|20" not in state                                       # no poster overlay: the show's poster is not badged


def test_taking_a_card_overlay_away_gives_the_servers_own_cards_back(test_db, isolated_overlay_files):
    client = CardClient()
    with_cards = _config({"episode_info": [_card("episode_info")], "rating": [{"name": "Posters"}]})
    engine = _engine(test_db, client, FakeMetadata({}), with_cards)
    engine.run()
    engine.flush()
    assert len(_state_items(test_db)) == 3
    client.episodes["2"].pop()                                         # the special is gone from the server
    without = _config({"rating": [{"name": "Posters"}]})
    after = _engine(test_db, client, FakeMetadata({}), without)
    stats = after.run()
    after.flush()
    assert stats["restored"] == 2 and sorted(client.resets) == [("201", "metadata://card/201"), ("202", "metadata://card/202")]
    assert _state_items(test_db) == {} and client.episode_listings == 2   # listed again only to give the cards back
    client.episode_listings = 0
    assert _engine(test_db, client, FakeMetadata({}), without).run()["restored"] == 0 and client.episode_listings == 0


def test_overlays_off_restores_cards_by_their_own_ids(test_db, isolated_overlay_files):
    client = CardClient()
    cfg = _config({"episode_info": [_card("episode_info")]})
    engine = _engine(test_db, client, FakeMetadata({}), cfg)
    engine.run()
    engine.flush()
    off = _engine(test_db, client, FakeMetadata({}), {**cfg, "types": {k: {**v, "enabled": False} for k, v in cfg["types"].items()}})
    stats = off.run()
    off.flush()
    assert stats["restored"] == 3 and len(client.resets) == 3 and _state_items(test_db) == {}


def test_episode_records_are_only_forgotten_by_a_listing_that_holds_episodes(test_db, isolated_overlay_files):
    client = CardClient()
    engine = _engine(test_db, client, FakeMetadata({}), _config({"episode_info": [_card("episode_info")]}))
    engine.run()
    engine.flush()
    shows = client.get_library_items("2")
    assert engine.forget_gone("srv", "2", shows) == 0                          # the shows alone say nothing about the episodes
    assert engine.forget_gone("srv", "2", shows + client.get_library_episodes("2")[:2], episodes=True) == 1
    engine.flush()
    assert sorted(_state_items(test_db)) == ["srv|201", "srv|202"]


# ── the servers' episode listings ────────────────────────────────────────────

def _episode_row(rating_key, season, number, **attrs):
    row = _video(rating_key, "1080", f"/tv/S{season:02}E{number:02}.mkv", parent=21, grandparent=20)
    for key, value in {"title": f"Ep {number}", "index": str(number), "parentIndex": str(season), "grandparentTitle": "Live", "thumb": f"/library/metadata/{rating_key}/thumb/1",
                       "guid": f"plex://episode/{rating_key}", "grandparentGuid": "plex://show/abc", "addedAt": "1700000000", "originallyAvailableAt": "2024-03-02", **attrs}.items():
        row.set(key, str(value))
    return row


def test_plex_lists_a_librarys_episodes_from_one_raw_listing():
    client = make_plex([FakeSection(1, "Movies", "movie"), FakeSection(2, "TV", "show")])
    asked = []

    def query(path, **kwargs):
        asked.append(path)
        root = Element("MediaContainer")
        if "X-Plex-Container-Start=0&" in path:
            root.extend([_episode_row(301, 1, 1, audienceRating="7.5", contentRating="TV-14", year="2024"), _episode_row(302, 0, 2, guid="local://302")])
        return root

    client.server.query = query
    first, special = client.get_library_episodes("machine1:/library/sections/2")
    assert asked == ["/library/sections/2/all?type=4&X-Plex-Container-Start=0&X-Plex-Container-Size=500"]
    assert (first.item_id, first.item_type, first.title, first.index, first.season_index, first.show_id, first.parent_id) == ("301", "episode", "Ep 1", 1, 1, "20", "21")
    assert (first.parent_title, first.show_guid, first.library_key, first.library_name) == ("Live", "plex://show/abc", "machine1:/library/sections/2", "TV")
    assert (first.ratings, first.content_rating, first.year, first.release_date, first.thumb_path) == ({"audience": 7.5}, "TV-14", 2024, "2024-03-02", "/library/metadata/301/thumb/1")
    assert first.added_at.startswith("2023-11-1") and first.client is client and first.native is None
    assert (special.season_index, special.index, special.ratings) == (0, 2, {})
    assert client.get_library_episodes("1") == [] and client.get_library_episodes("nope") == []   # a movie library has none

    # An episode's images live in its show's bundle; one Plex could not match has a bundle of its own.
    show = MediaServerItem(item_id="20", item_type="show", title="Live", guid="plex://show/abc")
    assert bundle_identity(first, show) == bundle_identity(first) == ("TV Shows", "plex://show/abc")
    assert bundle_identity(special, show) == ("TV Shows", "local://302")
    assert bundle_identity(MediaServerItem(item_id="9", item_type="episode", title="?")) is None
    folder = plex_uploads_dir("/meta", first, show)
    assert folder == plex_bundle_dir("/meta", "plex://show/abc", "show") / "Uploads" / "posters" / "seasons" / "1" / "episodes" / "1"
    assert plex_uploads_dir("/meta", special, show) == plex_bundle_dir("/meta", "local://302", "show") / "Uploads" / "posters" / "seasons" / "0" / "episodes" / "2"
    assert plex_uploads_dir("/meta", first, show, "background") is None and plex_uploads_dir("/meta", MediaServerItem(item_id="9", item_type="episode", title="?", index=1), show) is None

    # One of a show's episodes by its numbers: the show's leaves are listed once.
    asked.clear()
    assert client.find_episode(show, 0, 2).item_id == "302" and client.find_episode(show, 1, 1).item_id == "301" and client.find_episode(show, 4, 4) is None
    assert asked == ["/library/metadata/20/allLeaves?X-Plex-Container-Start=0&X-Plex-Container-Size=500"]
    # The media listing files an episode under itself too, and an episode's own files can be asked for.
    media = client.library_media("2")
    assert sorted(media) == ["20", "21", "301", "302"] and [f["path"] for f in media["302"]] == ["/tv/S00E02.mkv"]
    assert client.item_media(first) and asked[-1].startswith("/library/metadata/301?X-Plex")


def test_plex_unlocks_episodes_like_any_other_item():
    client = make_plex([FakeSection(2, "TV", "show")])
    episode = MediaServerItem(item_id="301", item_type="episode", title="Ep", library_key="machine1:/library/sections/2")
    assert client.unlock_images([episode], [IMAGE_KIND_POSTER]) == set()
    assert client.server.calls == [("/library/sections/2/all?type=4&id=301&thumb.locked=0", "put", None)]


def test_jellyfin_lists_a_librarys_episodes_that_have_a_file(monkeypatch):
    rows = [
        {"Id": "e1", "Type": "Episode", "Name": "Pilot", "IndexNumber": 1, "ParentIndexNumber": 1, "SeriesId": "s1", "SeasonId": "s1a", "SeriesName": "Live",
         "ImageTags": {"Primary": "tag1"}, "CommunityRating": 8.1, "PremiereDate": "2024-03-02T00:00:00Z", "LocationType": "FileSystem", "Path": "/tv/a.mkv"},
        {"Id": "e2", "Type": "Episode", "Name": "Later", "IndexNumber": 2, "ParentIndexNumber": 1, "SeriesId": "s1", "SeasonId": "s1a", "SeriesName": "Live", "LocationType": "Virtual"},
        {"Id": "e3", "Type": "Episode", "Name": "Extra", "IndexNumber": 4, "ParentIndexNumber": 0, "SeriesId": "s1", "SeasonId": "s1z", "SeriesName": "Live", "Path": "/tv/x.mkv"},
    ]
    asked = []

    def items(params, _data):
        asked.append(dict(params))
        return {"Items": rows if params.get("startIndex", 0) == 0 else [], "TotalRecordCount": len(rows)}

    client, _session = make_jellyfin(monkeypatch, {"/Items": items})
    first, special = client.get_library_episodes("srv123:lib1")          # the placeholder for a missing episode is left out
    assert (asked[0]["parentId"], asked[0]["includeItemTypes"], asked[0]["recursive"]) == ("lib1", "Episode", "true")
    assert (first.item_id, first.item_type, first.title, first.index, first.season_index, first.show_id, first.parent_title) == ("e1", "episode", "Pilot", 1, 1, "s1", "Live")
    assert (first.ratings, first.thumb_path, first.library_key, first.release_date) == ({"audience": 8.1}, "/Items/e1/Images/Primary", "srv123:lib1", "2024-03-02T00:00:00Z")
    assert (special.season_index, special.index, special.thumb_path) == (0, 4, None)
    show = MediaServerItem(item_id="s1", item_type="show", title="Live", library_key="srv123:lib1")
    assert client.find_episode(show, 0, 4).item_id == "e3" and client.find_episode(show, 1, 2) is None and asked[-1]["parentId"] == "s1"
    # A season or a movie carries no show or season number of its own.
    season = client._parse_item({"Id": "s1a", "Type": "Season", "Name": "Season 1", "IndexNumber": 1, "SeriesId": "s1"})
    assert (season.show_id, season.season_index) == (None, None)


# ── cards in the Plex bundles and in the Tools ───────────────────────────────

def _card_folder(root, guid, season, number):
    folder = plex_bundle_dir(str(root), guid, "show") / "Uploads" / "posters" / "seasons" / str(season) / "episodes" / str(number)
    folder.mkdir(parents=True)
    return folder


def test_only_uploads_are_ever_removed_from_an_episodes_folder(tmp_path):
    episode = _episode(201, 1, 1)
    show = MediaServerItem(item_id="20", item_type="show", title="Live", guid="plex://show/abc")
    folder = _card_folder(tmp_path, show.guid, 1, 1)
    ours, old = "a" * 40, "b" * 40
    for name in (ours, old, "tv.plex.agents.series_" + "c" * 40):   # the last one is Plex's own
        (folder / name).write_bytes(b"x" * 10)
    assert prune_plex_uploads(str(tmp_path), episode, show, {ours}, dry_run=True).removed == 1 and (folder / old).is_file()
    result = prune_plex_uploads(str(tmp_path), episode, show, {ours})
    assert (result.removed, result.freed) == (1, 10) and sorted(f.name for f in folder.iterdir()) == sorted([ours, "tv.plex.agents.series_" + "c" * 40])
    assert prune_plex_uploads(str(tmp_path), episode, show, None).removed == 1                # a reset: every upload goes, Plex's file stays
    assert [f.name for f in folder.iterdir()] == ["tv.plex.agents.series_" + "c" * 40]

    # A show in two libraries has one bundle: what the other copy's same episode shows is kept.
    other_show = MediaServerItem(item_id="50", item_type="show", title="Live", guid=show.guid)
    theirs = "d" * 40
    for name in (ours, theirs, old):
        (folder / name).write_bytes(b"y")

    class Shared:
        asked = []

        def shared_copies(self, item, parent=None):
            return [show, other_show]

        def find_episode(self, copy, season_index, index):
            self.asked.append((copy.item_id, season_index, index))
            return _episode(501, season_index, index, show="50")

        def selected_image_key(self, item, kind):
            return f"upload://posters/seasons/1/episodes/1/{theirs}"

    shared = Shared()
    assert prune_plex_uploads(str(tmp_path), episode, show, {ours}, client=shared).removed == 1 and shared.asked == [("50", 1, 1)]
    assert sorted(f.name for f in folder.iterdir() if len(f.name) == 40) == sorted([ours, theirs])


def test_the_card_kind_belongs_to_episodes_alone():
    plex, jellyfin, tofa = type("P", (), {"server_type": "plex"})(), type("J", (), {"server_type": "jellyfin"})(), type("T", (), {"server_type": "tofa"})()
    episode, season, movie = _episode(1, 1, 1), _item(2, "season", "S1", None, index=1), _item(3, "movie", "Film", 2020)
    assert [k for k in IMAGE_KINDS if kind_applies(plex, episode, k)] == [IMAGE_KIND_CARD] == [k for k in IMAGE_KINDS if kind_applies(jellyfin, episode, k)]
    assert [k for k in IMAGE_KINDS if kind_applies(plex, season, k)] == ["poster"]
    assert [k for k in IMAGE_KINDS if kind_applies(plex, movie, k)] == ["poster", "background", "logo", "squareart"]
    assert [k for k in IMAGE_KINDS if kind_applies(jellyfin, movie, k)] == ["poster", "background", "logo"] == [k for k in IMAGE_KINDS if kind_applies(tofa, movie, k)]
    # A server says which images its item takes: a Tofa collection has no logo to reset.
    picky = type("T", (), {"server_type": "tofa", "takes_image": lambda self, item, kind: kind != "logo"})()
    assert [k for k in IMAGE_KINDS if kind_applies(picky, _item(4, "collection", "Set", None), k)] == ["poster", "background"]
    assert server_kind(IMAGE_KIND_CARD) == IMAGE_KIND_POSTER and server_kind("logo") == "logo"
    # A reset that names no kinds leaves the cards alone and a profile can switch them on; a cleanup takes them by default.
    assert IMAGE_KIND_CARD in IMAGE_KINDS and IMAGE_KIND_CARD not in RESET_DEFAULT_KINDS
    for tool_id in ("plex_cleanup", "plex_reset_posters", "jellyfin_reset_posters"):
        tool = TOOLS[tool_id]
        assert IMAGE_KIND_CARD in tool.kinds
        assert (IMAGE_KIND_CARD in tool.default_settings(None)["kinds"]) == (tool_id == "plex_cleanup")
        kinds = tool.normalize_settings(None, {"kinds": ["card", "poster"]})["kinds"]
        assert kinds == ["poster", "card"]
    assert "squareart" not in TOOLS["jellyfin_reset_posters"].kinds


def _tools(test_db, client):
    return PosterTools(test_db, instances=[INSTANCE], library_configs=LIBRARIES, client_factory=lambda inst: client)


def test_resetting_cards_puts_every_episode_back_and_forgets_its_badge(test_db, isolated_overlay_files):
    client = CardClient()
    engine = _engine(test_db, client, FakeMetadata({}), _config({"episode_info": [_card("episode_info")], "rating": [{"name": "Posters", "options": {"fallback_tmdb": False}}]}),
                     sources=_sources(isolated_overlay_files, 20))
    client.items["2"][0].ratings = {"audience": 9.0}
    engine.run()
    engine.flush()
    assert sorted(_state_items(test_db)) == ["srv|20", "srv|201", "srv|202", "srv|203"]
    test_db.add(OverlayItem(instance="srv", item_id="999", item_type="episode", library="2", sig="s"))   # an episode the server no longer lists
    test_db.commit()

    # Posters only (what a run with no kinds named does): no episode is listed or touched, no episode record is dropped.
    client.episode_listings = 0
    rehearsal = _tools(test_db, client).reset_posters(dry_run=True)
    assert client.episode_listings == 0 and rehearsal["items"] == 4               # 1 movie, 2 shows, 1 season

    stats = _tools(test_db, client).reset_posters(kinds=[IMAGE_KIND_CARD])
    assert stats["reset"] == 3 and stats["failed"] == 0 and stats["items"] == 7   # the episodes are walked beside the rest, and only they are reset
    assert sorted(client.resets) == [("201", "poster"), ("202", "poster"), ("203", "poster")]   # the server knows a card as the episode's poster
    assert [kinds for _ids, kinds in client.unlocked] == [["poster"]] and sorted(client.unlocked[0][0]) == ["201", "202", "203"]
    assert sorted(_state_items(test_db)) == ["srv|20"]                            # the show's badge stays: its poster was not reset


def test_a_card_reset_asks_plex_only_about_episodes_with_an_upload_in_their_folder(test_db, isolated_overlay_files):
    """With the Metadata folder set, an episode whose folder holds no upload (Plex's own agent
    files do not count) already shows the server's own card: no unlock, no image list, no select.
    An episode whose show has no bundle under the path is still asked: that says nothing."""
    root = isolated_overlay_files / "plexmeta"
    client = CardClient()
    show = client.items["2"][0]
    show.guid = "plex://show/abc"
    save_plex_metadata_paths(test_db, {"srv": str(root)})
    (plex_bundle_dir(str(root), show.guid, "show") / "Uploads" / "posters").mkdir(parents=True)
    (_card_folder(root, show.guid, 1, 1) / ("a" * 40)).write_bytes(b"ours")                 # S01E01 shows an upload, from any app
    (_card_folder(root, show.guid, 1, 2) / "tv.plex.agents.series_x").write_bytes(b"own")  # S01E02 holds only Plex's own image
    test_db.add(OverlayItem(instance="srv", item_id="202", item_type="episode", library="2", sig="s"))  # a stale badge record
    test_db.commit()

    rehearsal = _tools(test_db, client).reset_posters(kinds=[IMAGE_KIND_CARD], dry_run=True)
    assert (rehearsal["reset"], rehearsal["already"]) == (1, 2)
    stats = _tools(test_db, client).reset_posters(kinds=[IMAGE_KIND_CARD])
    assert client.resets == [("201", "poster")] and [ids for ids, _kinds in client.unlocked] == [["201"]]
    assert (stats["reset"], stats["already"], stats["failed"]) == (1, 2, 0)
    assert "srv|202" not in _state_items(test_db)                                 # nothing of ours can show there: its record goes

    # A path with no bundle for the show: every episode is asked again.
    client.resets.clear()
    save_plex_metadata_paths(test_db, {"srv": str(isolated_overlay_files / "elsewhere")})
    assert _tools(test_db, client).reset_posters(kinds=[IMAGE_KIND_CARD])["reset"] == 3 and len(client.resets) == 3


def test_cleaning_cards_prunes_the_episode_folders(test_db, isolated_overlay_files):
    root = isolated_overlay_files / "plexmeta"
    client = CardClient()
    show = client.items["2"][0]
    show.guid = "plex://show/abc"
    save_plex_metadata_paths(test_db, {"srv": str(root)})
    (plex_bundle_dir(str(root), show.guid, "show") / "Uploads" / "posters").mkdir(parents=True)
    shown = {"201": "a" * 40, "202": "b" * 40}
    client.selected_poster_key = lambda item: f"upload://posters/seasons/x/episodes/y/{shown[item.item_id]}" if item.item_id in shown else ""
    for lib in (client.items, client.seasons, client.episodes):
        for item in (i for items in lib.values() for i in items):
            item.client = client
    first, second = _card_folder(root, show.guid, 1, 1), _card_folder(root, show.guid, 1, 2)
    for name in (shown["201"], "c" * 40, "d" * 40, "tv.plex.agents.series_x"):
        (first / name).write_bytes(b"z" * 4)
    (second / shown["202"]).write_bytes(b"z")                                      # one upload: nothing in it can be superseded

    assert _tools(test_db, client).plex_cleanup(kinds=["poster"])["plex_pruned"] == 0 and client.episode_listings == 0   # a run without cards lists no episodes
    assert _tools(test_db, client).plex_cleanup(dry_run=True)["plex_pruned"] == 2 and len(list(first.iterdir())) == 4          # cards are among the default kinds
    stats = _tools(test_db, client).plex_cleanup(kinds=[IMAGE_KIND_CARD])
    assert (stats["plex_pruned"], stats["plex_freed_bytes"]) == (2, 8)
    assert sorted(f.name for f in first.iterdir()) == sorted([shown["201"], "tv.plex.agents.series_x"]) and [f.name for f in second.iterdir()] == [shown["202"]]


def test_cleanup_still_tidies_posters_when_the_episodes_cannot_be_listed(test_db, isolated_overlay_files):
    root = isolated_overlay_files / "plexmeta"
    client = CardClient()
    show = client.items["2"][0]
    show.guid = "plex://show/abc"
    save_plex_metadata_paths(test_db, {"srv": str(root)})
    (plex_bundle_dir(str(root), show.guid, "show") / "Uploads" / "posters").mkdir(parents=True)
    with_episodes = _tools(test_db, client).plex_cleanup(dry_run=True)["items"]

    def no_episodes(_library_key):
        raise RuntimeError("the server timed out")

    client.get_library_episodes = no_episodes
    assert _tools(test_db, client).plex_cleanup(dry_run=True)["items"] == with_episodes - 3   # everything but the three episodes
    # A reset has to know every episode, so there the library is left out whole.
    assert _tools(test_db, client).reset_posters(kinds=[IMAGE_KIND_CARD], dry_run=True)["reset"] == 0


# ── the page's preview ───────────────────────────────────────────────────────

def test_the_preview_draws_a_card_overlay_on_the_sample_card(client, test_db, isolated_overlay_files):
    info = get_type("episode_info")
    body = {"type": "episode_info", "canvas": "card", "placement": info.card_placement(), "options": info.default_options(),
            "others": [{"type": "rating", "variant": "high", "placement": get_type("rating").card_placement(), "options": {}},
                       {"type": "status", "placement": {}, "options": {}}]}             # a type that badges no cards is not drawn on one
    resp = client.post("/api/overlays/preview", json=body)
    assert resp.status_code == 200
    with Image.open(io.BytesIO(resp.content)) as img:
        assert img.size == (1920, 1080)
    x, y, w, h = (int(v) for v in resp.headers["X-Overlay-Rect"].split(","))
    assert x + w == 1920 - 35 and y + h == 1080 - 35 and resp.headers["X-Overlay-Text"] == "S02E05"
    assert [layer["type"] for layer in json.loads(resp.headers["X-Overlay-Layers"])] == ["rating"]
    assert client.post("/api/overlays/preview", json={**body, "type": "status", "others": []}).status_code == 400
    assert client.post("/api/overlays/preview", json={**body, "canvas": "poster", "others": []}).status_code == 400   # Episode Info badges no posters
    poster = client.post("/api/overlays/preview", json={"type": "rating", "placement": {}, "options": {}})
    with Image.open(io.BytesIO(poster.content)) as img:
        assert img.size == (1000, 1500)


def test_the_page_is_told_what_kind_of_server_each_instance_is(client, test_db, isolated_overlay_files):
    """A card overlay that reaches a Jellyfin library shows where Jellyfin's episode list cuts a card."""
    from models.setting import upsert_setting

    assert client.get("/api/overlays/config").json()["server_types"] == {}
    upsert_setting(test_db, "plex_instances", json.dumps([{"name": "Den", "url": "http://p", "api_key": "k"}, {"name": "Jelly", "url": "http://j", "api_key": "k", "type": "jellyfin"}]))
    test_db.commit()
    assert client.get("/api/overlays/config").json()["server_types"] == {"Den": "plex", "Jelly": "jellyfin"}
