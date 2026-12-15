"""Asset cleanup: a collection TMDB gave no answer for keeps what it has.

A collection of a library in another language is matched to the drives by the English name
TMDB gives it. On a run where TMDB does not answer for it, nothing on the drives matches it,
which looked the same as its poster and artwork having left the drives.
"""

import requests
from unidecode import unidecode

from models.artwork_drive import ArtworkDrive
from models.drive import Drive
from models.setting import upsert_setting
from services.asset_renamer import AssetRenamerService
from asset_helpers import _collection, _make_folder, _movie, _run, _seed_artwork, _series

GREENLAND, CAMP_ROCK = "末日逃生（系列）", "摇滚夏令营（系列）"


class _Answer:
    def __init__(self, payload):
        self._payload = payload

    def raise_for_status(self):
        pass

    def json(self):
        return self._payload


def _tmdb(monkeypatch, unreachable=()):
    """TMDB knows Camp Rock and Greenland by their zh-CN names; a search for a name in ``unreachable`` fails."""
    answers = {
        ("/search/collection", GREENLAND): {"results": [{"id": 840465, "name": GREENLAND}]},
        ("/search/collection", CAMP_ROCK): {"results": [{"id": 148055, "name": CAMP_ROCK}]},
        ("/collection/840465", None): {"id": 840465, "name": "Greenland Collection"},
        ("/collection/148055", None): {"id": 148055, "name": "Camp Rock Collection"},
    }

    def fake_get(url, params=None, timeout=None):
        path, query = url.split("/3", 1)[1], (params or {}).get("query")
        if query in unreachable:
            raise requests.ConnectionError("down")
        return _Answer(answers.get((path, query), {"results": []}))

    monkeypatch.setattr("services.tmdb.requests.get", fake_get)
    monkeypatch.setattr("core.rate_limiter.tmdb_bucket.acquire", lambda: None)
    monkeypatch.setattr("services.tmdb.time.sleep", lambda seconds: None)


def _listed(server_title):
    """A collection as the media fetch lists one of a zh-CN library."""
    return {**_collection(unidecode(server_title)), "server_title": server_title, "language": "zh-CN"}


def _media():
    return {
        "movies": [_movie("Inception", 2010, "/m/Inception (2010)")],
        "shows": [_series("Living Show", 2015, "/tv/Living Show (2015)", tvdb_id=42)],
        "collections": [_listed(GREENLAND), _listed(CAMP_ROCK), _collection("Marvel")],
    }


def _drives(test_db, tmp_path):
    """Drives that hold a poster and a logo for both TMDB collections, under their English names."""
    posters = tmp_path / "posters"
    posters.mkdir()
    for name in ("Greenland Collection.jpg", "Camp Rock Collection.jpg"):
        (posters / name).write_bytes(b"img")
    artwork = tmp_path / "artwork"
    for name in ("Greenland Collection.png", "Camp Rock Collection.png"):
        _seed_artwork(artwork, logo=name)
    drive = Drive(name="Drive A", drive_id="drive-a", style_type="MM2K", subscribed=True, custom_path=str(posters))
    artwork_drive = ArtworkDrive(name="Maker", drive_id="maker", subscribed=True, custom_path=str(artwork))
    test_db.add_all([drive, artwork_drive])
    test_db.commit()
    upsert_setting(test_db, "poster_drive_priority", '{"drive_ids": [%d]}' % drive.id)
    upsert_setting(test_db, "artwork_drive_priority", '{"drive_ids": [%d]}' % artwork_drive.id)
    upsert_setting(test_db, "tmdb_api_key", "fake-key")
    test_db.commit()


def _placed(dest):
    """What an earlier run placed: both TMDB collections, and one the drives no longer hold."""
    folders = [unidecode(GREENLAND), unidecode(CAMP_ROCK), "Marvel"]
    for folder in folders:
        _make_folder(dest, folder, ["poster.jpg", "logo.png"])
        _make_folder(dest / "tmp", folder, ["poster.jpg"])
    return folders


def _left(dest, folder):
    return sorted(
        str(path.relative_to(dest)) for path in (dest / folder, dest / "tmp" / folder)
        if path.is_dir() for path in path.iterdir()
    )


def test_a_collection_tmdb_gave_no_answer_for_keeps_its_poster_and_artwork(test_db, tmp_path, monkeypatch):
    dest = tmp_path / "assets"
    greenland, camp_rock, marvel = _placed(dest)
    _drives(test_db, tmp_path)
    _tmdb(monkeypatch, unreachable=[GREENLAND])
    media = _media()

    AssetRenamerService(test_db)._enrich_collections_with_tmdb(media)
    result = _run(test_db, dest, media, dry_run=False)

    everything = [f"{greenland}/logo.png", f"{greenland}/poster.jpg", f"tmp/{greenland}/poster.jpg"]
    assert _left(dest, greenland) == everything
    assert _left(dest, camp_rock) == [name.replace(greenland, camp_rock) for name in everything]
    # The one the drives no longer hold is still cleaned up
    assert _left(dest, marvel) == []
    assert (result["counts"]["removed_posters"], result["counts"]["removed_artwork"]) == (2, 1)


def test_once_tmdb_answers_what_left_the_drives_is_removed_again(test_db, tmp_path, monkeypatch):
    dest = tmp_path / "assets"
    greenland, camp_rock, _ = _placed(dest)
    _drives(test_db, tmp_path)
    (tmp_path / "posters" / "Greenland Collection.jpg").unlink()
    (tmp_path / "artwork" / "logos" / "Greenland Collection.png").unlink()
    service = AssetRenamerService(test_db)

    _tmdb(monkeypatch, unreachable=[GREENLAND])
    media = _media()
    service._enrich_collections_with_tmdb(media)
    _run(test_db, dest, media, dry_run=False)
    assert len(_left(dest, greenland)) == 3

    _tmdb(monkeypatch)
    media = _media()
    service._enrich_collections_with_tmdb(media)
    _run(test_db, dest, media, dry_run=False)
    assert _left(dest, greenland) == []
    assert len(_left(dest, camp_rock)) == 3


def test_flat_files_of_a_collection_tmdb_gave_no_answer_for_are_kept(test_db, tmp_path, monkeypatch):
    dest = tmp_path / "assets"
    dest.mkdir()
    greenland, camp_rock = unidecode(GREENLAND), unidecode(CAMP_ROCK)
    for name in (greenland, camp_rock, "Marvel"):
        (dest / f"{name}.jpg").write_bytes(b"img")
        (dest / f"{name}-logo.png").write_bytes(b"img")
    _drives(test_db, tmp_path)
    _tmdb(monkeypatch, unreachable=[GREENLAND])
    media = _media()

    AssetRenamerService(test_db)._enrich_collections_with_tmdb(media)
    _run(test_db, dest, media, dry_run=False)

    assert sorted(path.name for path in dest.iterdir()) == sorted(
        f"{name}{end}" for name in (greenland, camp_rock) for end in (".jpg", "-logo.png")
    )
