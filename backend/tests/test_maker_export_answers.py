"""What the maker export routes that answer plain data answer with, whole."""
import os
from io import BytesIO

import pytest
from PIL import Image

from models.setting import Setting


def _folder(db, key, folder):
    db.add(Setting(key=key, value=str(folder)))
    db.commit()


def _export(folder, name, mtime):
    path = folder / name
    path.write_bytes(b"xy")
    os.utime(path, (mtime, mtime))


def test_the_export_list_answers_with_these_fields_and_no_others(client, test_db, tmp_path):
    assert client.get("/api/maker-tools/poster-exports", params={"tmdb_id": 1}).json() == {"folders": [], "files": [], "truncated": False, "seasons": []}

    posters, images, gone = tmp_path / "posters", tmp_path / "cl2k", tmp_path / "gone"
    posters.mkdir()
    images.mkdir()
    _folder(test_db, "poster_export_folder", posters)
    _folder(test_db, "psd_image_export_folder", images)
    _folder(test_db, "psd_image_export_folder_mm2k", gone)
    _export(posters, "Dark (2017) {tmdb-70523}.jpg", 1000.5)
    _export(posters, "Dark (2017) {tmdb-70523} - Season 1.jpg", 2000)
    _export(posters, "Dark (2017) {tmdb-70523} - Season 1 (2).jpg", 3000)
    _export(posters, "Dark (2017) {tmdb-70523} - Collection.jpg", 4000)
    _export(images, "Alien (1979) {tmdb-348}.png", 5000)
    _export(images, "notes.txt", 6000)

    listed = client.get("/api/maker-tools/poster-exports", params={"tmdb_id": 70523, "title": "Dark", "year": 2017, "media_type": "season", "season_number": 1})
    assert listed.json() == {
        "folders": [
            {"source": "poster", "folder": str(posters), "exists": True},
            {"source": "cl2k", "folder": str(images), "exists": True},
            {"source": "mm2k", "folder": str(gone), "exists": False},
        ],
        "files": [
            {"name": "Alien (1979) {tmdb-348}.png", "source": "cl2k", "size": 2, "mtime": 5000.0, "season": None, "collection": False,
             "match": None, "requested": False, "selected": False},
            {"name": "Dark (2017) {tmdb-70523} - Collection.jpg", "source": "poster", "size": 2, "mtime": 4000.0, "season": None, "collection": True,
             "match": None, "requested": False, "selected": False},
            {"name": "Dark (2017) {tmdb-70523} - Season 1 (2).jpg", "source": "poster", "size": 2, "mtime": 3000.0, "season": 1, "collection": False,
             "match": "exact", "requested": True, "selected": True},
            {"name": "Dark (2017) {tmdb-70523} - Season 1.jpg", "source": "poster", "size": 2, "mtime": 2000.0, "season": 1, "collection": False,
             "match": "exact", "requested": True, "selected": False},
            {"name": "Dark (2017) {tmdb-70523}.jpg", "source": "poster", "size": 2, "mtime": 1000.5, "season": None, "collection": False,
             "match": "item", "requested": False, "selected": False},
        ],
        "truncated": False,
        "seasons": [1],
    }


def test_saving_gallery_artwork_answers_with_these_fields_and_no_others(client, test_db, tmp_path, monkeypatch):
    logo = BytesIO()
    Image.new("RGBA", (10, 4), (255, 0, 0, 255)).save(logo, "PNG")
    fetched = []
    monkeypatch.setattr("api.maker_export._fetch_tmdb_image_bytes", lambda path, key: fetched.append(path) or logo.getvalue())
    _folder(test_db, "artwork_logo_export_folder", tmp_path)
    sent = {"path": "/logo.png", "subtype": "logo", "title": "Dark", "media_type": "tv", "year": 2017, "tmdb_id": 70523}
    name = "Dark (2017) {tmdb-70523} - logo.png"
    assert client.post("/api/maker-tools/artwork-exports", json=sent).json() == {"status": "added", "written": name}
    assert (tmp_path / name).is_file()
    # The file is already there: nothing is fetched until the overwrite is confirmed
    assert client.post("/api/maker-tools/artwork-exports", json=sent).json() == {"status": "exists", "written": name}
    assert fetched == ["/logo.png"]
    assert client.post("/api/maker-tools/artwork-exports", json={**sent, "confirm_overwrite": True}).json() == {"status": "added", "written": name}
    assert fetched == ["/logo.png", "/logo.png"]


def test_asking_whether_an_artwork_export_is_there_answers_with_these_fields_and_no_others(client, test_db, tmp_path):
    _folder(test_db, "background_export_folder", tmp_path)
    name = "Alien (1979) {tmdb-348} - background.jpg"
    assert client.get(f"/api/maker-tools/artwork-exports/background/{name}").json() == {"exists": False}
    (tmp_path / name).write_bytes(b"jpg")
    assert client.get(f"/api/maker-tools/artwork-exports/background/{name}").json() == {"exists": True}


@pytest.mark.parametrize("route, key, query", [
    ("psd-exports/Dune (2021).psd", "psd_export_folder", {}),
    ("psd-exports/Dune (2021).psd", "psd_export_folder_mm2k", {"style": "MM2K"}),
    ("image-exports/Dune (2021).jpg", "psd_image_export_folder", {}),
    ("image-exports/Dune (2021).jpg", "psd_image_export_folder_mm2k", {"style": "MM2K"}),
    ("logo-exports/Dune (2021).png", "logo_export_folder", {}),
    ("squareart-exports/Dune (2021) - squareart.jpg", "squareart_export_folder", {}),
    ("background-exports/Dune (2021) - background.jpg", "background_export_folder", {}),
    ("poster-exports/Dune (2021) - Season 2.jpg", "poster_export_folder", {}),
])
def test_a_save_answers_with_the_file_and_the_folder_it_went_to(client, test_db, tmp_path, route, key, query):
    _folder(test_db, key, tmp_path / "saved")

    answer = client.put(f"/api/maker-tools/{route}", params=query, content=b"bytes").json()

    name = route.split("/", 1)[1]
    assert answer == {"filename": name, "saved": True, "folder": str(tmp_path / "saved")}
    assert (tmp_path / "saved" / name).read_bytes() == b"bytes"
