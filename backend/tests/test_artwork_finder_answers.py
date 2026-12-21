"""What the Artwork Finder routes that answer plain data answer with, whole."""
import base64
import io
import json
import shutil

from PIL import Image

import modules.artwork_pull as artwork_pull
import services.artwork_finder as af
from api.idarr import SETTING_MAKER_IDARR_CONFIG
from core.config import settings as app_settings
from core.job_queue import job_queue
from models.setting import upsert_setting
from services import text_logo
from test_artwork_finder_api import _ANDOR, _SEASON, _TVDB_STILL, _jpg_bytes, _png_bytes, _set_asset_scope, _set_tmdb_key

DUNE = {"sync_target_index": 0, "title": "Dune", "media_type": "movie", "year": 2021, "tmdb_id": 438631}


def _saved(scope, written, subfolder, **changed):
    return {"success": True, "status": "added", "written": written, "subfolder": subfolder, "archived": False, "source_dir": str(scope), **changed}


def _fetches_an_image(monkeypatch, size=(1920, 1080)):
    monkeypatch.setattr(af, "_download_bytes", lambda *a, **k: _jpg_bytes(size=size))


def test_the_candidates_answer_with_these_fields_and_no_others(client, test_db, monkeypatch):
    _set_tmdb_key(test_db)
    monkeypatch.setattr(af, "list_candidates", lambda *a, **k: {
        "logos": [{"source": "tmdb", "ref": "/l.png", "width": 800, "height": 300, "language": "en", "off_white_pct": 0.25, "is_white": True, "origin": "Alien"}],
        "backgrounds": [{"source": "tvdb", "ref": "https://artworks.thetvdb.com/b.jpg", "width": 3840, "height": 2160, "language": None},
                        {"source": "fanart", "ref": "https://assets.fanart.tv/b.jpg"}],
        "squareart": [{"source": "gracenote", "ref": "https://metadata-static.plex.tv/s.jpg", "width": None, "height": None}],
        "posters": [{"source": "apple", "ref": "https://is1-ssl.mzstatic.com/p.jpg", "width": 2000, "height": 3000, "language": "en"}],
        "plex_available": True,
    })

    answer = client.get("/api/artwork-finder/candidates", params={"tmdb_id": 8091, "media_type": "collection", "title": "Alien Collection"})

    nothing_more = {"width": None, "height": None, "language": None, "off_white_pct": None, "is_white": None, "origin": None}
    assert answer.json() == {
        "logos": [{"source": "tmdb", "ref": "/l.png", "width": 800, "height": 300, "language": "en", "off_white_pct": 0.25, "is_white": True, "origin": "Alien"}],
        "backgrounds": [{**nothing_more, "source": "tvdb", "ref": "https://artworks.thetvdb.com/b.jpg", "width": 3840, "height": 2160},
                        {**nothing_more, "source": "fanart", "ref": "https://assets.fanart.tv/b.jpg"}],
        "squareart": [{**nothing_more, "source": "gracenote", "ref": "https://metadata-static.plex.tv/s.jpg"}],
        "posters": [{**nothing_more, "source": "apple", "ref": "https://is1-ssl.mzstatic.com/p.jpg", "width": 2000, "height": 3000, "language": "en"}],
        "plex_available": True,
    }


def test_adding_a_candidate_answers_with_these_fields_and_no_others(client, test_db, tmp_path, monkeypatch):
    _set_asset_scope(test_db, str(tmp_path))
    _fetches_an_image(monkeypatch)
    sent = {**DUNE, "subtype": "background", "source": "tmdb", "ref": "/x.jpg"}
    name = "Dune (2021) {tmdb-438631} - background.jpg"

    assert client.post("/api/artwork-finder/add", json=sent).json() == _saved(tmp_path, name, "backgrounds")
    assert client.post("/api/artwork-finder/add", json=sent).json() == _saved(tmp_path, name, "backgrounds", status="exists")
    assert client.post("/api/artwork-finder/add", json={**sent, "confirm_overwrite": True}).json() == _saved(tmp_path, name, "backgrounds", archived=True)


def test_cropping_square_art_answers_with_these_fields_and_no_others(client, test_db, tmp_path, monkeypatch):
    _set_asset_scope(test_db, str(tmp_path))
    _fetches_an_image(monkeypatch, size=(400, 200))
    sent = {**DUNE, "source": "tmdb", "ref": "/p.jpg", "x": 100, "y": 0, "size": 200}
    name = "Dune (2021) {tmdb-438631} - squareart.jpg"

    assert client.post("/api/artwork-finder/crop-square", json=sent).json() == _saved(tmp_path, name, "squareart")
    assert client.post("/api/artwork-finder/crop-square", json=sent).json() == _saved(tmp_path, name, "squareart", status="exists")


def test_a_seasons_episodes_answer_with_these_fields_and_no_others(client, test_db, tmp_path, monkeypatch):
    _set_tmdb_key(test_db)
    _set_asset_scope(test_db, str(tmp_path))
    upsert_setting(test_db, "tvdb_api_key", "tvdb-key")
    test_db.commit()
    monkeypatch.setattr(af, "_tmdb_get", lambda path, key, **params: _SEASON)
    monkeypatch.setattr("services.tvdb.fetch_season_episodes", lambda **asked: [
        {"number": 1, "aired": "2022-09-21", "name": "Kassa", "image": _TVDB_STILL}, {"number": 2, "aired": None, "name": "", "image": ""}])
    (tmp_path / "cards").mkdir()
    (tmp_path / "cards" / "Andor (2022) {tmdb-83867} {tvdb-393189} - S01E02.jpg").write_bytes(b"x")
    card = "Andor (2022) {tmdb-83867} {tvdb-393189} - S01E0%d.jpg"

    assert client.get("/api/artwork-finder/episodes", params={**_ANDOR, "season": 1, "sync_target_index": 0}).json() == {"season": 1, "episodes": [
        {"season": 1, "episode": 1, "name": "Kassa", "air_date": "2022-09-21", "source": "tmdb", "ref": "/one.jpg", "filename": card % 1, "have": False},
        {"season": 1, "episode": 2, "name": "That Would Be Me", "air_date": "2022-09-21", "source": "tmdb", "ref": "", "filename": card % 2, "have": True},
    ]}
    # Asked of TheTVDB, and with no scope to look in
    assert client.get("/api/artwork-finder/episodes", params={**_ANDOR, "season": 1, "source": "tvdb"}).json() == {"season": 1, "episodes": [
        {"season": 1, "episode": 1, "name": "Kassa", "air_date": "2022-09-21", "source": "tvdb", "ref": _TVDB_STILL, "filename": card % 1, "have": False},
        {"season": 1, "episode": 2, "name": "", "air_date": None, "source": "tvdb", "ref": "", "filename": card % 2, "have": False},
    ]}


def test_adding_an_episode_card_answers_with_these_fields_and_no_others(client, test_db, tmp_path, monkeypatch):
    _set_asset_scope(test_db, str(tmp_path))
    _fetches_an_image(monkeypatch)
    sent = {**_ANDOR, "sync_target_index": 0, "season": 1, "episode": 1, "ref": "/one.jpg"}
    name = "Andor (2022) {tmdb-83867} {tvdb-393189} - S01E01.jpg"

    assert client.post("/api/artwork-finder/add-card", json=sent).json() == _saved(tmp_path, name, "cards")
    assert client.post("/api/artwork-finder/add-card", json=sent).json() == _saved(tmp_path, name, "cards", status="exists")
    assert client.post("/api/artwork-finder/add-card", json={**sent, "confirm_overwrite": True}).json() == _saved(tmp_path, name, "cards", archived=True)


def test_the_scopes_items_answer_with_these_fields_and_no_others(client, test_db, tmp_path, monkeypatch):
    art, posters = tmp_path / "art", tmp_path / "posters"
    for folder in (art / "logos", art / "backgrounds", art / "squareart", posters):
        folder.mkdir(parents=True)
    upsert_setting(test_db, SETTING_MAKER_IDARR_CONFIG, json.dumps({"sync_targets": [
        {"personal_drive_id": "a", "source_dir": str(art), "label": "My Artwork", "is_asset_drive": True},
        {"personal_drive_id": "b", "source_dir": str(posters), "label": "CL2K Drive"},
    ]}))
    test_db.commit()
    (art / "logos" / "Dune (2021) {tmdb-438631} - logo.png").write_bytes(b"x")
    (art / "backgrounds" / "Harry Potter Collection {tmdb-1241} - background.jpg").write_bytes(b"x")
    (art / "squareart" / "Andor (2022) {tmdb-83867} {tvdb-393189} {imdb-tt9253284} - squareart.jpg").write_bytes(b"x")
    (posters / "Alien Collection {tmdb-8091}.jpg").write_bytes(b"x")
    monkeypatch.setattr(artwork_pull, "_items_from_poster_drives", lambda db, ids: [af.FinderItem(title="Dune", year=2021, tmdb_id=438631, imdb_id="tt1160419")])

    assert client.get("/api/artwork-finder/scope-items", params={"sync_target_index": 0}).json() == {
        "items": [
            {"title": "Andor", "year": 2022, "media_type": "tv", "tmdb_id": 83867, "tvdb_id": 393189, "imdb_id": "tt9253284", "missing": ["logo", "background"]},
            {"title": "Dune", "year": 2021, "media_type": "movie", "tmdb_id": 438631, "tvdb_id": None, "imdb_id": None, "missing": ["background", "squareart"]},
            {"title": "Harry Potter Collection", "year": None, "media_type": "collection", "tmdb_id": 1241, "tvdb_id": None, "imdb_id": None, "missing": ["logo", "squareart"]},
        ],
        "total": 3, "scope_label": "My Artwork", "source": "scope",
    }
    assert client.get("/api/artwork-finder/scope-items", params={"sync_target_index": 0, "source": "poster_scope", "item_scope_index": 1}).json() == {
        "items": [{"title": "Alien Collection", "year": None, "media_type": "collection", "tmdb_id": 8091, "tvdb_id": None, "imdb_id": None,
                   "missing": ["logo", "background", "squareart"]}],
        "total": 1, "scope_label": "My Artwork", "source": "poster_scope",
    }
    assert client.get("/api/artwork-finder/scope-items", params={"sync_target_index": 0, "source": "poster_drives"}).json() == {
        "items": [{"title": "Dune", "year": 2021, "media_type": "movie", "tmdb_id": 438631, "tvdb_id": None, "imdb_id": "tt1160419", "missing": ["background", "squareart"]}],
        "total": 1, "scope_label": "My Artwork", "source": "poster_drives",
    }


def _one_bundled_image(tmp_path, monkeypatch):
    bundled = tmp_path / "bundled"
    bundled.mkdir()
    (bundled / "film-square.jpg").write_bytes(_jpg_bytes(size=(400, 400)))
    monkeypatch.setattr("api.artwork_finder.BUNDLED_ARTWORK_DIR", bundled)
    monkeypatch.setattr(app_settings, "config_dir", tmp_path / "config")
    return {"name": "film-square.jpg", "path": "film-square.jpg", "source": "bundled", "width": 400, "height": 400}


def test_the_picker_folder_answers_with_these_fields_and_no_others(client, tmp_path, monkeypatch):
    shipped = _one_bundled_image(tmp_path, monkeypatch)
    art_dir = str(tmp_path / "config" / "artwork" / "art")
    assert client.get("/api/artwork-finder/local-folder").json() == {
        "folder": "", "art_dir": art_dir, "backgrounds": [], "squareart": [shipped], "truncated": False, "error": None}

    stash, chosen = tmp_path / "config" / "artwork" / "art", tmp_path / "chosen"
    stash.mkdir(parents=True)
    (chosen / "sub").mkdir(parents=True)
    (stash / "mine.png").write_bytes(_png_bytes(size=(1600, 900)))
    (chosen / "sub" / "wide.jpg").write_bytes(_jpg_bytes(size=(1920, 1080)))
    listed = {
        "folder": str(chosen), "art_dir": art_dir,
        "backgrounds": [{"name": "mine.png", "path": "mine.png", "source": "art", "width": 1600, "height": 900},
                        {"name": "wide.jpg", "path": "sub/wide.jpg", "source": "folder", "width": 1920, "height": 1080}],
        "squareart": [shipped], "truncated": False, "error": None,
    }
    assert client.put("/api/artwork-finder/local-folder", json={"folder": str(chosen)}).json() == listed
    assert client.get("/api/artwork-finder/local-folder").json() == listed

    shutil.rmtree(chosen)
    assert client.get("/api/artwork-finder/local-folder").json() == {
        **listed, "backgrounds": listed["backgrounds"][:1], "error": "Folder not found on the server."}


def test_adding_a_picked_file_answers_with_these_fields_and_no_others(client, test_db, tmp_path, monkeypatch):
    _one_bundled_image(tmp_path, monkeypatch)
    scope = tmp_path / "scope"
    scope.mkdir()
    _set_asset_scope(test_db, str(scope))
    sent = {**DUNE, "subtype": "squareart", "source": "bundled", "path": "film-square.jpg"}
    name = "Dune (2021) {tmdb-438631} - squareart.jpg"

    assert client.post("/api/artwork-finder/add-local", json=sent).json() == _saved(scope, name, "squareart")
    assert client.post("/api/artwork-finder/add-local", json=sent).json() == _saved(scope, name, "squareart", status="exists")
    assert client.post("/api/artwork-finder/add-local", json={**sent, "confirm_overwrite": True}).json() == _saved(scope, name, "squareart", archived=True)


def test_the_text_logo_fonts_answer_with_these_fields_and_no_others(client, tmp_path, monkeypatch):
    bebas = text_logo.BUNDLED_FONT_DIR / "BebasNeue-Regular.ttf"
    own, shipped = tmp_path / "config" / "artwork" / "fonts", tmp_path / "shipped"
    own.mkdir(parents=True)
    shipped.mkdir()
    shutil.copy(bebas, own / "MyCustom.ttf")
    shutil.copy(bebas, shipped / "BebasNeue-Regular.ttf")
    monkeypatch.setattr(app_settings, "config_dir", tmp_path / "config")
    monkeypatch.setattr(text_logo, "BUNDLED_FONT_DIR", shipped)

    assert client.get("/api/artwork-finder/text-logo/fonts").json() == {"fonts": [
        {"id": "MyCustom", "label": "MyCustom", "source": "config"},
        {"id": "BebasNeue-Regular", "label": "Bebas Neue Regular", "source": "bundled"},
    ]}


def test_a_text_logo_preview_answers_with_these_fields_and_no_others(client):
    answer = client.post("/api/artwork-finder/text-logo/preview", json={"top": "THE", "main": "JAMES BOND", "suffix": "COLLECTION"}).json()

    with Image.open(io.BytesIO(base64.b64decode(answer["png_base64"]))) as image:
        assert answer == {"png_base64": answer["png_base64"], "width": image.width, "height": image.height}
        assert image.format == "PNG" and image.width > image.height > 0


def test_adding_a_text_logo_answers_with_these_fields_and_no_others(client, test_db, tmp_path):
    _set_asset_scope(test_db, str(tmp_path))
    sent = {"sync_target_index": 0, "title": "James Bond Collection", "media_type": "collection", "tmdb_id": 645, "main": "JAMES BOND"}
    name = "James Bond Collection {tmdb-645} - logo.png"

    assert client.post("/api/artwork-finder/text-logo", json=sent).json() == _saved(tmp_path, name, "logos")
    assert client.post("/api/artwork-finder/text-logo", json=sent).json() == _saved(tmp_path, name, "logos", status="exists")
    assert client.post("/api/artwork-finder/text-logo", json={**sent, "confirm_overwrite": True}).json() == _saved(tmp_path, name, "logos", archived=True)


def test_starting_a_batch_pull_answers_with_these_fields_and_no_others(client, test_db, tmp_path, monkeypatch):
    _set_tmdb_key(test_db)
    _set_asset_scope(test_db, str(tmp_path))
    queued = []
    monkeypatch.setattr(job_queue, "submit", lambda run, job_id, *more, **named: queued.append(job_id))

    answer = client.post("/api/artwork-finder/batch-pull", json={"sync_target_index": 0, "source": "scope", "types": ["logo"]})

    assert answer.json() == {"job_id": queued[0], "message": "Artwork Pull queued (scope)"}
