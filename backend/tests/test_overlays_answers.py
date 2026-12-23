"""What the overlays routes that answer plain data answer with, whole."""
import io
import json

from PIL import Image

from models.setting import Setting
from services.overlays import images, lookups, sharing
from services.overlays.config import normalize_config
from services.overlays.registry import describe_types, get_type
from test_overlay_border_links import _holiday
from test_overlays import _seed_items
from test_overlays_sharing import _png, _row

_TYPE_KEYS = ["status", "rating", "content_rating", "streaming", "resolution", "audio", "languages", "edition", "mediastinger", "episode_info", "custom"]
_FRESH_CONFIG = {
    "enabled": False, "all_libraries": True, "libraries": [], "badge_server_posters": False, "badge_server_cards": False,
    "badge_video_frames": True, "prune_plex_uploads": True,
    "types": {key: {"enabled": False, "overlays": []} for key in _TYPE_KEYS},
}
_PLACEMENT_KEYS = {
    "horizontal_align", "horizontal_offset", "vertical_align", "vertical_offset", "font", "font_weight", "font_size", "font_color",
    "letter_spacing", "stroke_width", "stroke_color", "back_enabled", "back_style", "back_color", "back_padding", "back_min_width",
    "back_max_width", "back_radius", "back_line_color", "back_line_width", "gradient_start", "gradient_mode", "gradient_angle",
    "gradient_spread", "gradient_band_offset", "gradient_band_height", "gradient_band_left", "gradient_band_right", "gradient_band_curve",
}


def _differences(got, expected, where="answer"):
    """Where two answers differ. 1 and 1.0 differ, and so do true and 1: the page gets what is written."""
    if type(got) is not type(expected):
        return [f"{where}: {got!r} is not {expected!r}"]
    if isinstance(expected, dict):
        found = [f"{where}: keys {sorted(set(got) ^ set(expected))}"] if set(got) != set(expected) else []
        return found + [d for key in expected if key in got for d in _differences(got[key], expected[key], f"{where}.{key}")]
    if isinstance(expected, list):
        found = [f"{where}: {len(got)} entries, not {len(expected)}"] if len(got) != len(expected) else []
        return found + [d for n, (g, e) in enumerate(zip(got, expected)) for d in _differences(g, e, f"{where}[{n}]")]
    return [] if got == expected else [f"{where}: {got!r} is not {expected!r}"]


def _store(db, **settings):
    db.add_all([Setting(key=key, value=value if isinstance(value, str) else json.dumps(value)) for key, value in settings.items()])
    db.commit()


def _no_queue(monkeypatch):
    submitted = []
    monkeypatch.setattr("api.overlays.job_queue", type("Q", (), {"submit": staticmethod(lambda *a, **_k: submitted.append(a))})())
    return submitted


def _image_bytes():
    buf = io.BytesIO()
    Image.new("RGB", (120, 40), (255, 0, 0)).save(buf, format="JPEG")
    return buf.getvalue()


def test_the_types_answer_is_what_the_registry_describes_key_for_key(client):
    answer = client.get("/api/overlays/types").json()
    assert list(answer) == ["types"] and [t["key"] for t in answer["types"]] == _TYPE_KEYS
    assert _differences(answer, json.loads(json.dumps({"types": describe_types()}))) == []
    for entry in answer["types"]:
        assert set(entry) == {
            "canvases", "card_schema", "card_placement", "key", "label", "description", "order", "targets", "needs", "hidden_placement",
            "hidden_placement_when", "placement_lock", "multi", "group_options", "schema", "variants", "default_placement", "default_options",
        }
        assert set(entry["default_placement"]) == _PLACEMENT_KEYS
        assert entry["card_placement"] is None or set(entry["card_placement"]) == _PLACEMENT_KEYS


def test_a_type_says_these_things_about_itself(client):
    types = {t["key"]: t for t in client.get("/api/overlays/types").json()["types"]}
    stinger = types["mediastinger"]
    assert {key: stinger[key] for key in stinger if key not in ("schema", "variants", "default_options")} == {
        "canvases": ["poster"], "card_schema": None, "card_placement": None, "key": "mediastinger", "label": "Credits Scenes",
        "description": "Marks a movie that has a scene during or after its credits, from TMDB's keywords.", "order": 70,
        "targets": ["movie"], "needs": ["tmdb", "keywords"], "hidden_placement": [],
        "hidden_placement_when": {"text": {"badge_style": ["icon", "color", "color_plain", "white", "white_plain"]}},
        "placement_lock": None, "multi": False, "group_options": None,
        "default_placement": {
            "horizontal_align": "left", "horizontal_offset": 35, "vertical_align": "top", "vertical_offset": 35,
            "font": "RobotoCondensed-Variable", "font_weight": "SemiBold", "font_size": 48, "font_color": "#FFFFFF", "letter_spacing": 6,
            "stroke_width": 0, "stroke_color": "#000000", "back_enabled": True, "back_style": "solid", "back_color": "#00000099",
            "back_padding": 9, "back_min_width": 105, "back_max_width": 0, "back_radius": 30, "back_line_color": "#FFFFFFFF",
            "back_line_width": 0, "gradient_start": "#0000008C", "gradient_mode": "center", "gradient_angle": 90, "gradient_spread": 20,
            "gradient_band_offset": 0, "gradient_band_height": 150, "gradient_band_left": 0, "gradient_band_right": 0,
            "gradient_band_curve": "linear",
        },
    }
    assert stinger["schema"][1] == {
        "kind": "number", "key": "badge_scale", "label": "Badge size (%)", "section": "Badge", "min": 10, "max": 400,
        "show_when": {"badge_style": ["icon"]}, "help": "100 is the icon's own size.",
    }
    assert stinger["schema"][4]["items"][0] == {
        "key": "post", "label": "Post credits",
        "fields": [
            {"kind": "text", "key": "text", "label": "Text", "show_when": {"badge_style": "text"},
             "help": "What the Text style draws for this scene. A scene with no text gets no badge."},
            {"kind": "color", "key": "font_color", "label": "Text color", "alpha": True, "optional": True, "show_when": {"badge_style": "text"},
             "help": "Blank = the default text color from the Text card."},
        ],
    }
    assert stinger["variants"][:2] == [
        {"key": "stinger", "label": "S icon", "option": "badge_style", "labels": {"icon": "S icon"}},
        {"key": "post", "label": "Post credits", "group": "scenes", "item": "post", "option": "badge_style",
         "labels": {"color": "Post credits", "color_plain": "Post credits", "white": "Post credits", "white_plain": "Post credits", "text": "Post credits"}},
    ]
    assert stinger["default_options"] == {
        "badge_style": "icon", "badge_scale": 100, "badge_width": 130,
        "scenes": {"post": {"enabled": True, "text": "PCS", "font_color": ""}, "mid": {"enabled": True, "text": "MCS", "font_color": ""},
                   "both": {"enabled": True, "text": "M+P", "font_color": ""}},
    }
    # A condition's field, as a custom overlay's badge list offers it.
    rules = {f["key"]: f for f in next(f for f in types["custom"]["schema"] if f["kind"] == "badges")["fields"]}
    assert set(rules["title"]) == {"key", "label", "group", "kind", "ops", "options", "help", "placeholder", "step", "pattern", "needs", "suggest", "multi", "start", "region", "offered"}
    # A type that badges episode cards brings a card's own fields and starting placement.
    assert types["episode_info"]["canvases"] == ["card"] and isinstance(types["episode_info"]["card_schema"], list)
    assert types["rating"]["canvases"] == ["poster", "card"] and "gradient_band_edge" not in types["rating"]["card_placement"]


def test_a_fresh_install_answers_with_the_default_settings(client):
    assert client.get("/api/overlays/config").json() == {
        "config": _FRESH_CONFIG, "has_tmdb_key": False, "library_configs": [], "badged_count": 0, "borders": [], "server_types": {},
    }


def test_the_settings_answer_with_the_servers_libraries_borders_and_badge_count(client, test_db):
    _store(
        test_db,
        tmdb_api_key=" key ",
        plex_instances=[
            {"name": "Plex", "url": "http://plex", "api_key": "k"},
            {"name": "Jelly", "url": "http://jelly", "api_key": "k", "type": "jellyfin"},
            {"name": "Half", "url": "", "api_key": "k"},
        ],
        plex_library_config=[
            {"instance_name": "Plex", "libraries": [
                {"title": "Movies", "key": 1, "type": "movie", "enabled": True},
                {"title": "Shows", "key": 2, "type": "show", "enabled": False},
                {"title": "Music", "key": 3, "type": "artist", "enabled": True},
                {"title": "Old", "key": "4", "enabled": True},
            ]},
            {"instance_name": "Jelly", "libraries": [{"title": "Shows", "key": "abc", "type": "show", "enabled": True}]},
            {"instance_name": "Gone", "libraries": [{"title": "Movies", "key": 9, "type": "movie", "enabled": True}]},
        ],
        border_replacer_plex_rules=[{"name": "Classics", "match": "label", "value": "Old", "mode": "include", "colors": ["#FFFFFF"]}],
    )
    _holiday(test_db, name="Winter", schedule="range(12/01-12/31)")
    _seed_items(test_db, 1, 2)
    answer = client.get("/api/overlays/config").json()
    assert answer == {
        "config": _FRESH_CONFIG,
        "has_tmdb_key": True,
        "library_configs": [
            {"instance_name": "Plex", "libraries": [{"title": "Movies", "key": 1, "type": "movie", "enabled": True}]},
            {"instance_name": "Jelly", "libraries": [{"title": "Shows", "key": "abc", "type": "show", "enabled": True}]},
        ],
        "badged_count": 2,
        "borders": [
            {"key": "holiday:Winter", "kind": "holiday", "name": "Winter", "detail": "12/01 to 12/31"},
            {"key": "rule:Classics", "kind": "rule", "name": "Classics", "detail": "label Old"},
        ],
        "server_types": {"Plex": "plex", "Jelly": "jellyfin"},
    }
    assert list(answer["server_types"]) == ["Plex", "Jelly"]


_SAVE = {
    "enabled": True, "all_libraries": False, "libraries": ["Plex:1"], "badge_server_posters": True, "badge_server_cards": True,
    "badge_video_frames": False, "prune_plex_uploads": False,
    "types": {
        "status": {"enabled": True, "overlays": [
            {"name": "Winter", "enabled": False, "all_libraries": False, "libraries": ["Plex:1"], "borders": ["holiday:Winter"],
             "placement": {"vertical_offset": 120, "gradient_band_edge": "bottom"}, "options": {"new_days": 7}},
        ]},
        "rating": {"enabled": True, "overlays": [
            {"name": "Posters"},
            {"name": "Cards", "canvas": "card", "placement": {"gradient_band_edge": "bottom", "horizontal_offset": 1500}},
            {"name": "Plain cards", "canvas": "card", "keep_in_crop": False},
        ]},
    },
}


def test_saving_the_settings_answers_with_what_was_stored(client, test_db):
    _seed_items(test_db, 1)
    saved = client.post("/api/overlays/config", json=_SAVE)
    assert saved.status_code == 200
    answer = saved.json()
    assert _differences(answer, {"success": True, "config": json.loads(json.dumps(normalize_config(_SAVE))), "badged_count": 1}) == []
    config = answer["config"]
    assert {key: value for key, value in config.items() if key != "types"} == {
        "enabled": True, "all_libraries": False, "libraries": ["Plex:1"], "badge_server_posters": True, "badge_server_cards": True,
        "badge_video_frames": False, "prune_plex_uploads": False,
    }
    assert list(config["types"]) == _TYPE_KEYS
    winter = config["types"]["status"]["overlays"][0]
    assert {key: value for key, value in winter.items() if key not in ("placement", "options")} == {
        "name": "Winter", "enabled": False, "all_libraries": False, "libraries": ["Plex:1"], "borders": ["holiday:Winter"], "canvas": "poster",
    }
    assert winter["placement"] == {**get_type("status").default_placement(), "vertical_offset": 120}  # a poster's placement never names a band edge
    assert winter["options"]["new_days"] == 7 and winter["options"] == get_type("status").normalize_options({"new_days": 7})
    posters, cards, plain = config["types"]["rating"]["overlays"]
    assert (posters["canvas"], cards["canvas"], plain["canvas"]) == ("poster", "card", "card")
    assert set(posters["placement"]) == _PLACEMENT_KEYS
    # A card's placement names its band's edge once it was saved with a placement of its own.
    assert set(cards["placement"]) == _PLACEMENT_KEYS | {"gradient_band_edge"}
    assert (cards["placement"]["gradient_band_edge"], cards["placement"]["horizontal_offset"]) == ("bottom", 1500)
    assert plain["placement"] == get_type("rating").card_placement()
    # A card overlay says whether its badges are kept inside a server's cropped view of a card; a poster overlay does not.
    assert (cards["keep_in_crop"], plain["keep_in_crop"]) == (True, False) and "keep_in_crop" not in posters and "keep_in_crop" not in winter
    assert set(plain["placement"]) == _PLACEMENT_KEYS
    # ... and the settings read answers with the same thing. A card saved with no placement gets its band's edge on that read.
    plain["placement"]["gradient_band_edge"] = "top"
    assert _differences(client.get("/api/overlays/config").json()["config"], config) == []


def test_rule_values_answer_with_the_field_the_values_and_who_did_not_answer(client, test_db, monkeypatch):
    monkeypatch.setattr(lookups, "_SHARED", {})
    monkeypatch.setattr(lookups, "read_arr_tags", lambda db, kind: [("Radarr", ["kids"]), ("Radarr 4k", None)])
    assert client.get("/api/overlays/rule-values/radarr_tag").json() == {
        "field": "radarr_tag",
        "values": [{"value": "kids", "instance": "Radarr", "label": "kids", "note": "Radarr"}],
        "unreachable": ["Radarr 4k"],
    }

    def read(path, params=None, timeout=None):
        if path == "/configuration/languages":
            return [{"iso_639_1": "fr", "english_name": "French", "name": "Français"}]
        assert path == "/search/keyword" and params["query"] == "based"
        return {"results": [{"id": 1, "name": "based on novel"}]}

    monkeypatch.setattr(lookups.tmdb, "read", read)
    # No TMDB key: the source is named as not answering.
    assert client.get("/api/overlays/rule-values/tmdb_keyword", params={"q": "based"}).json() == {"field": "tmdb_keyword", "values": [], "unreachable": ["TMDB"]}
    _store(test_db, tmdb_api_key="key")
    assert client.get("/api/overlays/rule-values/tmdb_keyword", params={"q": "based"}).json() == {
        "field": "tmdb_keyword", "values": [{"value": "based on novel", "label": "based on novel"}], "unreachable": [],
    }
    assert client.get("/api/overlays/rule-values/tmdb_keyword", params={"q": "b"}).json() == {"field": "tmdb_keyword", "values": [], "unreachable": []}
    assert client.get("/api/overlays/rule-values/original_language").json() == {
        "field": "original_language", "values": [{"value": "fr", "label": "French", "note": "fr"}], "unreachable": [],
    }
    typed = client.get("/api/overlays/rule-values/title")
    assert typed.status_code == 404 and typed.json() == {"detail": "This condition takes a typed value"}


def test_the_fonts_answer_with_each_fonts_weights(client):
    fonts = client.get("/api/overlays/fonts").json()
    assert list(fonts) == ["fonts"]
    by_id = {font["id"]: font for font in fonts["fonts"]}
    assert by_id["LiberationSans-Regular"] == {"id": "LiberationSans-Regular", "label": "Liberation Sans", "source": "bundled", "weights": []}
    assert by_id["RobotoCondensed-Variable"] == {
        "id": "RobotoCondensed-Variable", "label": "Roboto Condensed", "source": "bundled",
        "weights": ["Thin", "ExtraLight", "Light", "Regular", "Medium", "SemiBold", "Bold", "ExtraBold", "Black"],
    }
    assert all(set(font) == {"id", "label", "source", "weights"} for font in fonts["fonts"])


def test_a_types_images_answer_with_where_each_file_comes_from(client, monkeypatch, tmp_path):
    monkeypatch.setattr(images, "config_overlays_dir", lambda: tmp_path / "overlays")
    assert client.get("/api/overlays/images/mediastinger").json() == {
        "type": "mediastinger", "set": "icon", "set_label": "S icon", "fallback_label": "S icon", "noun": "badge",
        "folder": str(tmp_path / "overlays" / "mediastinger" / "icon"),
        "images": [{"key": "stinger", "label": "S icon", "source": "bundled", "custom": False}],
    }
    assert client.post("/api/overlays/images/streaming/netflix", params={"set": "color"}, files={"file": ("mine.jpg", _image_bytes(), "image/jpeg")}).status_code == 200
    colors = client.get("/api/overlays/images/streaming", params={"set": "color"}).json()
    assert {key: value for key, value in colors.items() if key != "images"} == {
        "type": "streaming", "set": "color", "set_label": "Color", "fallback_label": "White", "noun": "logo",
        "folder": str(tmp_path / "overlays" / "streaming" / "color"),
    }
    assert colors["images"][0] == {"key": "netflix", "label": "Netflix", "source": "custom", "custom": True}
    assert all(set(image) == {"key", "label", "source", "custom"} for image in colors["images"])
    assert {image["source"] for image in colors["images"]} <= {"custom", "bundled", "fallback", "none"}
    no_files = client.get("/api/overlays/images/status")
    assert no_files.status_code == 404 and no_files.json() == {"detail": "This overlay type has no image files"}
    no_set = client.get("/api/overlays/images/streaming", params={"set": "neon"})
    assert no_set.status_code == 400 and no_set.json()["detail"].startswith("Unknown image set (")


def test_removing_a_custom_image_answers_with_the_badge_it_was(client, monkeypatch, tmp_path):
    monkeypatch.setattr(images, "config_overlays_dir", lambda: tmp_path / "overlays")
    client.post("/api/overlays/images/streaming/netflix", params={"set": "color"}, files={"file": ("mine.jpg", _image_bytes(), "image/jpeg")})
    removed = {"success": True, "type": "streaming", "key": "netflix", "set": "color", "custom": False}
    assert client.delete("/api/overlays/images/streaming/netflix", params={"set": "color"}).json() == removed
    assert client.delete("/api/overlays/images/streaming/netflix", params={"set": "color"}).json() == removed  # nothing left to remove answers the same
    assert client.delete("/api/overlays/images/streaming/netflix").json() == {**removed, "set": "white"}
    unknown = client.delete("/api/overlays/images/streaming/nope")
    assert unknown.status_code == 404 and unknown.json() == {"detail": "Unknown logo"}


def test_the_export_options_count_the_replaced_images_per_type(client, monkeypatch, tmp_path):
    monkeypatch.setattr(images, "config_overlays_dir", lambda: tmp_path / "overlays")
    assert client.get("/api/overlays/export/options").json() == {"images": {}}
    for key in ("netflix", "hulu"):
        client.post(f"/api/overlays/images/streaming/{key}", files={"file": ("mine.jpg", _image_bytes(), "image/jpeg")})
    client.post("/api/overlays/images/mediastinger/stinger", files={"file": ("mine.jpg", _image_bytes(), "image/jpeg")})
    assert client.get("/api/overlays/export/options").json() == {"images": {"streaming": 2, "mediastinger": 1}}


def test_starting_a_run_answers_with_the_job_and_a_message(client, test_db, monkeypatch):
    submitted = _no_queue(monkeypatch)
    nothing = client.post("/api/overlays/run", json={})
    assert nothing.status_code == 400 and nothing.json() == {"detail": "Enable overlays and save before running. Nothing is badged to remove."}
    no_badges = client.post("/api/overlays/run", json={"mode": "restore"})
    assert no_badges.status_code == 400 and no_badges.json() == {"detail": "No item carries a badge. Nothing to remove."}
    client.post("/api/overlays/config", json={"enabled": True, "types": {"status": {"enabled": True}}})
    queued = client.post("/api/overlays/run", json={"dry_run": True, "mode": "full"})
    assert queued.status_code == 200 and len(submitted) == 1
    job_id = submitted[0][1]
    assert queued.json() == {"success": True, "job_id": job_id, "message": "Overlays run queued. Monitor progress via job status."}
    assert type(queued.json()["job_id"]) is int and submitted[0][2:] == (job_id, True, "full")
    # No body, and a mode the route does not know: an incremental run.
    assert client.post("/api/overlays/run").status_code == 200 and submitted[1][3:] == (False, "incremental")
    assert client.post("/api/overlays/run", json={"mode": "sideways"}).status_code == 200 and submitted[2][3:] == (False, "incremental")


def test_uploading_a_custom_overlays_picture_answers_with_its_id_and_kept_size(client, monkeypatch, tmp_path):
    monkeypatch.setattr(images, "config_overlays_dir", lambda: tmp_path / "overlays")

    answer = client.post("/api/overlays/badges", files={"file": ("ribbon.png", _png(), "image/png")}).json()

    assert _differences(answer, {"success": True, "id": answer["id"], "width": 80, "height": 40}) == []  # kept trimmed to what is drawn
    assert type(answer["id"]) is str and client.get(f"/api/overlays/badges/{answer['id']}").status_code == 200


def test_replacing_a_badges_image_answers_with_the_badge_and_the_size_sent(client, monkeypatch, tmp_path):
    monkeypatch.setattr(images, "config_overlays_dir", lambda: tmp_path / "overlays")
    upload = {"file": ("mine.jpg", _image_bytes(), "image/jpeg")}
    stored = {"success": True, "type": "streaming", "key": "netflix", "set": "color", "custom": True, "width": 120, "height": 40}

    assert _differences(client.post("/api/overlays/images/streaming/netflix", params={"set": "color"}, files=upload).json(), stored) == []
    assert _differences(client.post("/api/overlays/images/streaming/netflix", files=upload).json(), {**stored, "set": "white"}) == []


def _shared_file(client):
    """An export of a custom overlay with its picture, a streaming overlay and a replaced streaming image."""
    image_id = client.post("/api/overlays/badges", files={"file": ("ribbon.png", _png(), "image/png")}).json()["id"]
    client.post("/api/overlays/images/streaming/netflix", params={"set": "color"}, files={"file": ("mine.jpg", _image_bytes(), "image/jpeg")})
    client.post("/api/overlays/config", json={"enabled": True, "types": {
        "custom": {"enabled": True, "overlays": [{"name": "Awards", "options": {"badge": "image", "badges": [_row(1, "Ribbon", image=image_id)]}}]},
        "streaming": {"enabled": True, "overlays": [{"name": "Where to watch"}]},
    }})
    return client.get("/api/overlays/export", params={"overlays": "custom:0,streaming:0", "images": "streaming"}).content


def test_reading_a_shared_file_answers_with_its_overlays_and_images(client, test_db, monkeypatch, tmp_path):
    monkeypatch.setattr(images, "config_overlays_dir", lambda: tmp_path / "overlays")
    shared = _shared_file(client)

    answer = client.post("/api/overlays/import/read", files={"file": ("shared.zip", shared, "application/zip")}).json()

    assert _differences(answer, {
        "file": "shared.zip",
        "overlays": [
            {"index": 0, "type": "custom", "type_label": "Custom", "name": "Awards", "badges": 1, "images": 1, "missing_images": 0, "notes": []},
            {"index": 1, "type": "streaming", "type_label": answer["overlays"][1]["type_label"], "name": "Where to watch", "badges": None,
             "images": 0, "missing_images": 0, "notes": []},
        ],
        "images": [{"type": "streaming", "label": answer["overlays"][1]["type_label"], "noun": "logo", "count": 1, "replaces": 1}],
        "unknown": 0,
    }) == []
    with sharing.open_import(io.BytesIO(shared)) as found:
        assert _differences(answer, json.loads(json.dumps({"file": "shared.zip", **found.describe()}))) == []


def test_importing_from_a_shared_file_answers_with_the_overlays_switched_off_and_the_images_stored(client, test_db, monkeypatch, tmp_path):
    monkeypatch.setattr(images, "config_overlays_dir", lambda: tmp_path / "overlays")
    shared = _shared_file(client)

    answer = client.post("/api/overlays/import", files={"file": ("shared.zip", shared, "application/zip")}, data={"overlays": "0,1", "images": "streaming"}).json()

    assert list(answer) == ["success", "overlays", "images"] and answer["success"] is True and answer["images"] == {"streaming": 1}
    assert [(entry["type"], entry["overlay"]["name"], entry["overlay"]["enabled"]) for entry in answer["overlays"]] == [("custom", "Awards", False), ("streaming", "Where to watch", False)]
    for entry in answer["overlays"]:
        assert set(entry) == {"type", "overlay"}
        assert set(entry["overlay"]) == {"name", "enabled", "all_libraries", "libraries", "borders", "canvas", "placement", "options"}
        assert set(entry["overlay"]["placement"]) == _PLACEMENT_KEYS
    # Key for key what the file's reader hands over. Each read keeps the custom overlay's picture under a new id
    with sharing.open_import(io.BytesIO(shared)) as found:
        direct = json.loads(json.dumps({"success": True, **found.take([0, 1], ["streaming"])}))
    picture = answer["overlays"][0]["overlay"]["options"]["badges"][0]["image"]
    assert client.get(f"/api/overlays/badges/{picture}").status_code == 200
    direct["overlays"][0]["overlay"]["options"]["badges"][0]["image"] = picture
    assert _differences(answer, direct) == []
