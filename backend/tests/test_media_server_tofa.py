from urllib.parse import urlparse

import pytest

import util.media_server.tofa as tf
from util.media_server.client import create_media_server_client
from util.media_server.tofa import TofaClient
from util.media_server.types import (
    IMAGE_KIND_BACKGROUND,
    IMAGE_KIND_LOGO,
    IMAGE_KIND_POSTER,
    IMAGE_KIND_SQUAREART,
    MediaServerItem,
)


class FakeResponse:
    def __init__(self, json_data=None, status_code=200, headers=None):
        self.json_data = json_data
        self.status_code = status_code
        self.headers = headers or {}
        self.content = b"" if json_data is None and status_code == 204 else b"x"

    def raise_for_status(self):
        if self.status_code >= 400:
            raise tf.requests.exceptions.HTTPError(f"status {self.status_code}")

    def json(self):
        return self.json_data


class FakeSession:
    """Routes are keyed "METHOD /path"; a handler gets the call and returns JSON or a FakeResponse."""

    def __init__(self, routes):
        self.routes = routes
        self.headers = {}
        self.calls = []

    def request(self, method, endpoint, params=None, json=None, files=None, headers=None, timeout=None):
        path = urlparse(endpoint).path
        call = {"method": method, "path": path, "params": params or {}, "json": json, "files": files, "headers": headers}
        self.calls.append(call)
        handler = self.routes.get(f"{method} {path}")
        if handler is None:
            return FakeResponse(status_code=404)
        result = handler(call) if callable(handler) else handler
        return result if isinstance(result, FakeResponse) else FakeResponse(json_data=result)

    def made(self, method, path):
        return [c for c in self.calls if c["method"] == method and c["path"] == path]


SYSTEM_INFO = {"server_id": "srv1", "version": "0.14.0", "api_version": 201}
LIBRARIES = [
    {"id": "lib-m", "name": "Movies", "library_kind": "movie", "media_type": "movie", "paths": ["/media/movies"]},
    {"id": "lib-t", "name": "TV", "library_kind": "tv", "media_type": "tv", "paths": ["/media/tv"]},
]

MOVIE = {
    "id": "m1", "media_type": "movie", "title": "2 Fast 2 Furious", "release_date": "2003-06-05", "library_id": "lib-m",
    "tmdb_id": 584, "imdb_id": "tt0322259", "rating": 2.0827, "tofa_audience_rating": 57, "tofa_critics_rating": 36, "content_rating": "PG-13",
    "poster_path": "images/posters/aaa.jpg", "locked_fields": [], "cast": [{"name": "x"}],
    "provider_ids": [
        {"media_id": "m1", "provider": "tmdb", "provider_id": "584"},
        {"media_id": "m1", "provider": "tofa-connect", "provider_id": "584"},
        {"media_id": "m1", "provider": "imdb", "provider_id": "tt0322259"},
    ],
    "files": [{
        "id": "f1", "file_path": "/media/movies/2 Fast 2 Furious (2003)/2 Fast 2 Furious (2003).mkv", "available": True,
        "resolution": "3840x1600", "hdr": True, "dolby_vision_profile": 8, "video_codec": "HEVC", "duration_ms": 6_480_000,
        "bitrate": 12_000_000, "audio_tracks": [{"codec": "eac3", "channels": 6, "language": "eng", "atmos": True, "title": "English 5.1"}],
        "subtitle_tracks": [{"language": "spa"}, {"language": "eng"}],
    }],
}


def _episode(episode_id, number, file_path=None):
    files = [{"id": f"file-{episode_id}", "file_path": file_path, "available": True, "resolution": "1920x1080",
              "audio_tracks": [{"codec": "aac", "channels": 2, "language": "eng"}]}] if file_path else []
    return {"id": episode_id, "episode_number": number, "title": f"Episode {number}", "still_path": f"images/stills/{episode_id}.jpg", "files": files}


SHOW = {
    "id": "s1", "media_type": "tv", "title": "Ted Lasso", "release_date": "2020-08-14", "library_id": "lib-t",
    "tmdb_id": 97546, "poster_path": "images/posters/bbb.jpg", "locked_fields": ["poster_path"],
    "genres": ["Comedy"], "studios": ["Apple"],
    "provider_ids": [{"provider": "tvdb", "provider_id": "383203"}, {"provider": "tmdb", "provider_id": "97546"}],
    "files": [{"file_path": "/media/tv/Ted Lasso (2020) {tvdb-383203}/Season 01/Ted Lasso - S01E01.mkv", "available": True}],
    "seasons": [
        {"id": "se1", "season_number": 1, "title": "Season 1", "poster_path": "images/posters/se1.jpg", "episodes": [
            _episode("e1", 1, "/media/tv/Ted Lasso (2020) {tvdb-383203}/Season 01/Ted Lasso - S01E01.mkv"),
            _episode("e2", 2),
        ]},
        {"id": "se4", "season_number": 4, "title": "Season 4", "poster_path": None, "episodes": [_episode("e9", 1)]},
    ],
}


def _listing(rows):
    def handler(call):
        page = int(call["params"].get("page", 1))
        size = int(call["params"]["per_page"])
        return {"items": rows[(page - 1) * size:page * size], "total": len(rows), "total_pages": -(-len(rows) // size) or 1}
    return handler


def _batch(details):
    by_id = {d["id"]: d for d in details}
    return lambda call: [by_id[i] for i in call["json"]["ids"] if i in by_id]


def make_client(monkeypatch, routes=None):
    session = FakeSession({"GET /api/v1/system/info": SYSTEM_INFO, "GET /api/v1/libraries": LIBRARIES, **(routes or {})})
    monkeypatch.setattr(tf.requests, "Session", lambda: session)
    monkeypatch.setattr(tf.time, "sleep", lambda _seconds: None)
    return TofaClient("http://tofa.local/", "key123", app_version="0.20.2"), session


def library_routes(details):
    rows = [{"id": d["id"], "title": d["title"], "tmdb_id": d.get("tmdb_id")} for d in details]
    return {"GET /api/v1/media": _listing(rows), "POST /api/v1/media/batch": _batch(details)}


def item(item_type, item_id, **fields):
    return MediaServerItem(item_id=item_id, item_type=item_type, title=fields.pop("title", item_id), **fields)


def test_connects_with_a_bearer_key(monkeypatch):
    client, session = make_client(monkeypatch)
    assert client.connect_status and client.server_id == "srv1" and client.server_version == "0.14.0"
    assert session.headers["Authorization"] == "Bearer key123"


def test_no_answer_means_not_connected(monkeypatch):
    client, _ = make_client(monkeypatch, {"GET /api/v1/system/info": FakeResponse(status_code=401)})
    assert not client.connect_status


def test_factory_builds_a_tofa_client(monkeypatch):
    make_client(monkeypatch)
    client = create_media_server_client({"type": "tofa", "name": "Den", "url": "http://tofa.local", "api_key": "key123"})
    assert isinstance(client, TofaClient) and client.instance_name == "Den"


def test_libraries_map_kinds_and_folders(monkeypatch):
    client, session = make_client(monkeypatch)
    libraries = client.get_libraries()
    assert [(l.key, l.title, l.type, l.locations) for l in libraries] == [
        ("lib-m", "Movies", "movie", ["/media/movies"]), ("lib-t", "TV", "show", ["/media/tv"])]
    assert session.made("GET", "/api/v1/libraries")[0]["params"] == {"all": "true"}


def test_require_libraries_raises_without_an_answer(monkeypatch):
    client, _ = make_client(monkeypatch, {"GET /api/v1/libraries": FakeResponse(status_code=500)})
    with pytest.raises(ConnectionError):
        client.require_libraries()


def test_library_items_carry_ids_paths_and_attribution(monkeypatch):
    client, _ = make_client(monkeypatch, library_routes([MOVIE]))
    [movie] = client.get_library_items("srv1:lib-m")
    assert movie.item_type == "movie" and movie.title == "2 Fast 2 Furious" and movie.year == 2003
    assert movie.provider_ids == {"tmdb": "584", "imdb": "tt0322259"}  # tofa-connect left out
    assert movie.paths == ["/media/movies/2 Fast 2 Furious (2003)/2 Fast 2 Furious (2003).mkv"]
    assert movie.library_key == "srv1:lib-m" and movie.library_name == "Movies"
    assert movie.thumb_path == "/api/v1/artwork/m1/poster" and movie.content_rating == "PG-13"
    assert movie.ratings == {"audience": 5.7, "critic": 3.6}  # Tofa's own scores; `rating` is popularity
    assert movie.native == {} and movie.client is client
    assert movie.image_tag == "tofa:images/posters/aaa.jpg"


def test_a_show_path_is_its_own_folder(monkeypatch):
    client, _ = make_client(monkeypatch, library_routes([SHOW]))
    [show] = client.get_library_items("lib-t")
    assert show.item_type == "show" and show.paths == ["/media/tv/Ted Lasso (2020) {tvdb-383203}"]
    assert show.provider_ids == {"tvdb": "383203", "tmdb": "97546"}


def test_a_file_that_left_the_disk_is_not_one_of_the_titles_paths(monkeypatch):
    gone_movie = {"id": "f0", "file_path": "/media/movies/2 Fast 2 Furious/old.mkv", "available": False}
    client, _ = make_client(monkeypatch, library_routes([{**MOVIE, "files": [gone_movie, *MOVIE["files"]]}]))
    [movie] = client.get_library_items("lib-m")
    assert movie.paths == ["/media/movies/2 Fast 2 Furious (2003)/2 Fast 2 Furious (2003).mkv"]

    gone_episode = {"file_path": "/media/tv/Ted Lasso/Season 01/old.mkv", "available": False}
    client, _ = make_client(monkeypatch, library_routes([{**SHOW, "files": [gone_episode, *SHOW["files"]]}]))
    [show] = client.get_library_items("lib-t")
    assert show.paths == ["/media/tv/Ted Lasso (2020) {tvdb-383203}"]

    client, _ = make_client(monkeypatch, library_routes([{**MOVIE, "files": [gone_movie]}]))
    [movie] = client.get_library_items("lib-m")
    assert movie.paths == []


def test_a_long_library_is_read_in_pages_and_batches(monkeypatch):
    details = [{**MOVIE, "id": f"m{n}", "title": f"Movie {n}"} for n in range(230)]
    client, session = make_client(monkeypatch, library_routes(details))
    assert len(client.get_library_items("lib-m")) == 230
    assert [c["params"]["page"] for c in session.made("GET", "/api/v1/media")] == [1, 2]
    assert [len(c["json"]["ids"]) for c in session.made("POST", "/api/v1/media/batch")] == [50, 50, 50, 50, 30]
    assert [m.item_id for m in client.get_library_items("lib-m")] == [f"m{n}" for n in range(230)]  # the listing's order, from the kept read


def test_a_library_read_keeps_only_what_is_read(monkeypatch):
    """A show's whole record is hundreds of KB, most of it file details nothing reads: those are
    gone as the record arrives, and no item carries a record."""
    file = {**SHOW["seasons"][0]["episodes"][0]["files"][0], "download_options": [{"label": "Original"}], "format": {"container": "mkv"},
            "subtitle_tracks": [{"language": "eng", "codec": "subrip", "title": "English (SDH)"}]}
    episode = {**_episode("e1", 1), "files": [file], "overview": "A long text", "labels": {"new": True}}
    show = {**SHOW, "people": [{"name": "Jason Sudeikis"}], "overview": "A long text", "files": [file],
            "seasons": [{**SHOW["seasons"][0], "overview": "A long text", "episodes": [episode]}]}
    client, _ = make_client(monkeypatch, library_routes([show]))
    [listed], [season], [card] = client.get_library_items("lib-t"), client.get_library_seasons("lib-t"), client.get_library_episodes("lib-t")
    assert listed.native == season.native == card.native == {}
    assert listed.paths == ["/media/tv/Ted Lasso (2020) {tvdb-383203}"] and card.paths == [file["file_path"]]
    [(_read_at, kept)] = client._details_cache.values()
    assert not any(word in text for text in kept.values() for word in ("people", "overview", "labels", "download_options", "format", "subrip"))
    assert client.library_media("lib-t")["e1"][0]["subtitle_languages"] == ["eng"]


class _Noted(dict):
    """A record that notes each key asked of it, under the name of its level."""

    def __init__(self, data, level, read):
        super().__init__(data)
        self.level, self.read = level, read

    def get(self, key, default=None):
        self.read.setdefault(self.level, set()).add(key)
        return super().get(key, default)

    def __getitem__(self, key):
        self.read.setdefault(self.level, set()).add(key)
        return super().__getitem__(key)


def _noted(title, read):
    def file(data, level="file"):
        tracks = {key: [_Noted(t, level, read) for t in data.get(key) or []] for key, level in (("audio_tracks", "audio"), ("subtitle_tracks", "subtitle"))}
        return _Noted({**data, **tracks}, level, read)

    seasons = [
        _Noted({**season, "episodes": [_Noted({**e, "files": [file(f) for f in e.get("files") or []]}, "episode", read) for e in season["episodes"]]}, "season", read)
        for season in title.get("seasons") or []
    ]
    own = "show file" if title["media_type"] == "tv" else "file"
    return _Noted({**title, "files": [file(f, own) for f in title.get("files") or []], "seasons": seasons}, "title", read)


def test_every_key_read_of_a_library_record_is_a_kept_one(monkeypatch):
    """The listings are run over whole records that note each key asked of them. A key outside
    the kept lists would be missing from a real library read, where records arrive cut."""
    client, _ = make_client(monkeypatch, {"GET /api/v1/media": _listing([])})
    read = {}
    bare = {"id": "m2", "media_type": "movie", "files": [{"file_path": "/media/movies/Bare/Bare.mkv"}]}  # every fallback is asked for

    def records(*_args, **_kwargs):
        return [_noted(title, read) for title in (MOVIE, SHOW, bare)]

    monkeypatch.setattr(client, "_library_details", lambda local_id, on_page=None: iter(records()))
    monkeypatch.setattr(client, "_details", records)
    for key in ("lib-m", "lib-t"):
        client.get_library_items(key), client.get_library_seasons(key), client.get_library_episodes(key), client.library_media(key)
        client.find_by_field("genre", "comedy", key), client.field_values("studio", key), client.field_values("content_rating", key)
    client.search("fast"), client.find_by_title("fast"), client.find_by_provider_ids({"tmdb": "584"}, "movie", title="fast")
    client.get_collection_items(item("collection", "10"))
    kept = {
        "title": {*tf.TITLE_KEYS, "files", "seasons"}, "season": {*tf.SEASON_KEYS, "episodes"}, "episode": {*tf.EPISODE_KEYS, "files"},
        "file": {*tf.FILE_KEYS, "audio_tracks", "subtitle_tracks"}, "show file": set(tf.SHOW_FILE_KEYS),
        "audio": set(tf.AUDIO_KEYS), "subtitle": set(tf.SUBTITLE_KEYS),
    }
    assert set(read) == set(kept)  # every level was read
    assert {level: keys - kept[level] for level, keys in read.items()} == {level: set() for level in kept}


def test_one_read_serves_items_seasons_and_episodes(monkeypatch):
    client, session = make_client(monkeypatch, library_routes([SHOW]))
    client.get_library_items("lib-t")
    seasons = client.get_library_seasons("lib-t")
    episodes = client.get_library_episodes("lib-t")
    assert len(session.made("POST", "/api/v1/media/batch")) == 1
    assert [(s.item_id, s.index, s.child_count, s.virtual, s.parent_id) for s in seasons] == [
        ("se1", 1, 2, False, "s1"), ("se4", 4, 1, True, "s1")]  # every listed episode counts; virtual = none of them has a file
    assert seasons[0].thumb_path == "/cache/images/posters/se1.jpg" and seasons[1].thumb_path is None
    assert seasons[0].image_tag == "tofa:images/posters/se1.jpg" and seasons[1].image_tag == ""  # '' = no image, not "no tag"
    assert episodes[0].image_tag == "tofa:images/stills/e1.jpg"
    assert [(e.item_id, e.season_index, e.index, e.show_id) for e in episodes] == [("e1", 1, 1, "s1")]  # only episodes with a file


def test_a_kept_library_is_read_whole_again_after_fifteen_minutes(monkeypatch):
    client, session = make_client(monkeypatch, library_routes([SHOW]))
    clock = [1000.0]
    monkeypatch.setattr(tf.time, "monotonic", lambda: clock[0])
    client.get_library_items("lib-t")  # an upload job's index
    clock[0] += 14 * 60
    client.get_library_episodes("lib-t")  # the same job, badging what it had no file for
    assert len(session.made("POST", "/api/v1/media/batch")) == 1
    clock[0] += 2 * 60  # counted from the read, not from the last listing
    client.get_library_seasons("lib-t")
    assert len(session.made("POST", "/api/v1/media/batch")) == 2 and len(session.made("GET", "/api/v1/media")) == 2


def test_a_library_says_its_language_and_an_episode_its_own_tmdb_id(monkeypatch):
    libraries = [{**LIBRARIES[0], "settings": {"language": "en-US"}}, LIBRARIES[1]]
    first, second = SHOW["seasons"][0]["episodes"]
    show = {**SHOW, "seasons": [{**SHOW["seasons"][0], "episodes": [{**first, "tmdb_episode_id": 2145398}, {**second, "files": first["files"]}]}]}
    client, _ = make_client(monkeypatch, {"GET /api/v1/libraries": libraries, **library_routes([show])})
    assert client.library_language("lib-m") == "en-US" and client.library_language(client.global_library_key("lib-m")) == "en-US"
    assert client.library_language("lib-t") == ""
    assert [e.provider_ids for e in client.get_library_episodes("lib-t")] == [{"tmdb": "2145398"}, {}]


def _movies(monkeypatch, tmp_path, count=120, routes=None):
    """A movie library whose records a test can change, the way an upload does: (client, session, records, rows, poster file)."""
    records = {f"m{n}": {**MOVIE, "id": f"m{n}", "title": f"Movie {n}"} for n in range(count)}
    rows = [{"id": key, "title": row["title"]} for key, row in records.items()]

    def uploaded(call):
        title_id = call["path"].split("/")[4]
        records[title_id] = {**records[title_id], "poster_path": f"images/posters/manual-{len(session.made('POST', call['path']))}.jpg"}
        return {"status": "ok"}

    poster = tmp_path / "poster.jpg"
    poster.write_bytes(b"jpg")
    client, session = make_client(monkeypatch, {
        "GET /api/v1/media": _listing(rows),
        "POST /api/v1/media/batch": lambda call: [records[i] for i in call["json"]["ids"] if i in records],
        **{f"POST /api/v1/media/{key}/artwork/upload": uploaded for key in records},
        **(routes or {}),
    })
    return client, session, records, rows, str(poster)


def _batches(session):
    return [call["json"]["ids"] for call in session.made("POST", "/api/v1/media/batch")]


def test_an_upload_reads_only_its_own_title_again(monkeypatch, tmp_path):
    client, session, _records, _rows, poster = _movies(monkeypatch, tmp_path)
    movies = client.get_library_items("lib-m")
    assert [len(ids) for ids in _batches(session)] == [50, 50, 20]
    assert client.upload_image(movies[7], IMAGE_KIND_POSTER, poster)
    again = client.get_library_items("lib-m")
    assert _batches(session)[3:] == [["m7"]] and len(session.made("GET", "/api/v1/media")) == 1  # one small request, no new listing
    assert [m.item_id for m in again] == [m.item_id for m in movies]  # the listing's order stays
    assert again[7].image_tag == "tofa:images/posters/manual-1.jpg" and again[8].image_tag == movies[8].image_tag
    client.get_library_items("lib-m")
    assert len(_batches(session)) == 4  # read again once, not at every listing


def test_every_change_to_a_show_has_it_read_again(monkeypatch, tmp_path):
    poster = tmp_path / "poster.jpg"
    poster.write_bytes(b"jpg")
    client, session = make_client(monkeypatch, {
        **library_routes([SHOW]),
        "POST /api/v1/media/s1/artwork/upload": {"status": "ok"}, "POST /api/v1/media/s1/artwork": {"status": "ok"},
        "GET /api/v1/media/s1/refresh-status": {"last_refresh": {"id": "r1"}},
        "DELETE /api/v1/media/s1/artwork": {"removed": 1, "refreshing": 0},
    })
    season, [episode] = client.get_library_seasons("lib-t")[0], client.get_library_episodes("lib-t")
    changes = [
        lambda: client.upload_image(season, IMAGE_KIND_POSTER, str(poster)),  # a season's poster is in its show's record
        lambda: client.upload_image(episode, tf.IMAGE_KIND_CARD, str(poster)),  # and so is an episode's card
        lambda: client._choose("s1", {"type": "poster"}, {"url": "https://image.example/own.jpg"}),
        lambda: client._delete_upload("s1", {"type": "poster"}, "images/posters/manual-1.jpg"),
    ]
    for change in changes:
        before = len(_batches(session))
        assert change()
        client.get_library_items("lib-t")
        assert _batches(session)[before:] == [["s1"]]
    assert len(session.made("GET", "/api/v1/media")) == 1


def test_a_title_unlocked_and_refreshed_is_read_again_after_the_refresh(monkeypatch):
    locked = {**MOVIE, "poster_path": "images/posters/picked.jpg", "locked_fields": ["poster_path"]}  # picked on the server: no upload to delete

    def unlock(_call):
        client.get_library_items("lib-m")  # a listing that comes right before the unlock lands
        return {"status": "ok"}

    client, session = make_client(monkeypatch, {
        **library_routes([locked]), "GET /api/v1/media/m1": locked, "GET /api/v1/media/m1/refresh-status": {"last_refresh": {"id": "r1"}},
        "POST /api/v1/media/m1/unlock": unlock, "POST /api/v1/media/m1/refresh": {"status": "ok"},
    })
    [movie] = client.get_library_items("lib-m")
    assert client.reset_images(movie, [IMAGE_KIND_POSTER])[IMAGE_KIND_POSTER]
    client.get_library_items("lib-m")
    assert _batches(session) == [["m1"], ["m1"], ["m1"]]  # the first read, the listing before the unlock, and the one after the refresh


def test_a_collections_image_has_no_title_read_again(monkeypatch, tmp_path):
    client, session, _records, _rows, poster = _movies(monkeypatch, tmp_path, count=3, routes={
        "PUT /api/v1/collections/10/artwork/poster": {"status": "ok"}, "DELETE /api/v1/collections/10/artwork/poster": {"status": "ok"}})
    client.get_library_items("lib-m")
    collection = item("collection", "10")
    assert client.upload_image(collection, IMAGE_KIND_POSTER, poster) and client.reset_images(collection, [IMAGE_KIND_POSTER])[IMAGE_KIND_POSTER]
    client.get_library_items("lib-m")
    assert len(_batches(session)) == 1


def test_a_changed_title_that_gives_no_answer_has_the_library_read_whole(monkeypatch, tmp_path):
    client, session, records, _rows, poster = _movies(monkeypatch, tmp_path)
    answer = session.routes["POST /api/v1/media/batch"]
    session.routes["POST /api/v1/media/batch"] = lambda call: FakeResponse(status_code=500) if call["json"]["ids"] == ["m7"] else answer(call)
    movies = client.get_library_items("lib-m")
    client.upload_image(movies[7], IMAGE_KIND_POSTER, poster)
    again = client.get_library_items("lib-m")
    assert client.failed_requests == 1 and len(session.made("GET", "/api/v1/media")) == 2
    assert len(again) == 120 and again[7].image_tag == "tofa:images/posters/manual-1.jpg"  # never the record from before the upload
    assert [len(ids) for ids in _batches(session)] == [50, 50, 20, 1, 1, 1, 50, 50, 20]


def test_a_changed_title_gone_from_the_server_is_listed_no_more(monkeypatch, tmp_path):
    client, session, records, rows, poster = _movies(monkeypatch, tmp_path)
    movies = client.get_library_items("lib-m")
    client.upload_image(movies[7], IMAGE_KIND_POSTER, poster)
    del records["m7"]
    rows.pop(7)
    again = client.get_library_items("lib-m")
    assert len(again) == 119 and "m7" not in {m.item_id for m in again} and client.failed_requests == 0
    client.get_library_items("lib-m")
    assert len(session.made("GET", "/api/v1/media")) == 2  # the whole read it took is kept


def test_an_upload_that_lands_while_its_library_is_read_is_read_again(monkeypatch, tmp_path):
    client, session, _records, _rows, poster = _movies(monkeypatch, tmp_path)
    answer = session.routes["POST /api/v1/media/batch"]
    landed = []

    def batch(call):
        rows = answer(call)
        if "m7" in call["json"]["ids"] and len(landed) < 2:  # another worker's upload lands right after the record was read
            landed.append(client.upload_image(item("movie", "m7"), IMAGE_KIND_POSTER, poster))
        return rows

    session.routes["POST /api/v1/media/batch"] = batch
    first = client.get_library_items("lib-m")  # the whole read: holds the record from before the upload
    second = client.get_library_items("lib-m")  # reads m7 again, and the next upload lands meanwhile
    third = client.get_library_items("lib-m")
    assert landed == [True, True]
    assert [m[7].image_tag for m in (first, second, third)] == [
        "tofa:images/posters/aaa.jpg", "tofa:images/posters/manual-1.jpg", "tofa:images/posters/manual-2.jpg"]
    assert _batches(session)[3:] == [["m7"], ["m7"]]


def test_two_listings_at_once_cost_one_read(monkeypatch, tmp_path):
    import threading

    client, session, _records, _rows, _poster = _movies(monkeypatch, tmp_path, count=3)
    answer = session.routes["POST /api/v1/media/batch"]
    reading, go_on = threading.Event(), threading.Event()

    def batch(call):
        reading.set()
        go_on.wait(5)
        return answer(call)

    session.routes["POST /api/v1/media/batch"] = batch
    listed = []
    workers = [threading.Thread(target=lambda: listed.append(len(client.get_library_items("lib-m")))) for _ in range(2)]
    workers[0].start()
    assert reading.wait(5)
    workers[1].start()
    threading.Event().wait(0.1)  # the second listing is waiting on the first one's read by now
    go_on.set()
    for worker in workers:
        worker.join(5)
    assert listed == [3, 3] and len(_batches(session)) == 1 and len(session.made("GET", "/api/v1/media")) == 1


SEASON_ID, EPISODE_ID, SHOW_ID = (f"{n}0000000-0000-0000-0000-000000000000" for n in "123")


def test_get_item_takes_a_title_season_or_episode_id(monkeypatch):
    show = {**SHOW, "id": SHOW_ID, "seasons": [{**SHOW["seasons"][0], "id": SEASON_ID, "episodes": [
        {**SHOW["seasons"][0]["episodes"][0], "id": EPISODE_ID}]}]}
    kinds = {SEASON_ID: "season", EPISODE_ID: "episode"}

    def batch(call):
        [asked] = call["json"]["ids"]
        if asked == SHOW_ID:
            return [show]
        return [{**show, "batch_match": {"kind": kinds[asked], "id": asked}}] if asked in kinds else []

    client, session = make_client(monkeypatch, {"POST /api/v1/media/batch": batch})
    title, season, episode = (client.get_item(i) for i in (SHOW_ID, SEASON_ID, EPISODE_ID))
    assert (title.item_type, title.item_id, title.image_tag) == ("show", SHOW_ID, "tofa:images/posters/bbb.jpg")
    assert (season.item_type, season.item_id, season.parent_id, season.index, season.image_tag) == ("season", SEASON_ID, SHOW_ID, 1, "tofa:images/posters/se1.jpg")
    assert (episode.item_type, episode.item_id, episode.show_id, episode.season_index, episode.index) == ("episode", EPISODE_ID, SHOW_ID, 1, 1)
    assert client.get_item("40000000-0000-0000-0000-000000000000") is None and client.failed_requests == 0


def test_get_item_reads_a_collection_by_its_own_id(monkeypatch):
    client, session = make_client(monkeypatch, {"GET /api/v1/collections/9485": {"id": "9485", "name": "Fast", "poster_url": "images/posters/manual-c.jpg", "items": []}})
    collection = client.get_item("9485")
    assert (collection.item_type, collection.title, collection.image_tag) == ("collection", "Fast", "tofa:images/posters/manual-c.jpg")
    assert client.get_item("gone") is None
    assert len(session.made("GET", "/api/v1/collections/gone")) == 1 and client.failed_requests == 0  # a miss is an answer: no retries
    assert not session.made("POST", "/api/v1/media/batch")


def test_poster_size_comes_from_the_stored_image(monkeypatch):
    client, session = make_client(monkeypatch, {"HEAD /cache/images/posters/aaa.jpg": FakeResponse(headers={"Content-Length": "81564"})})
    assert client.poster_image_size(item("movie", "m1", image_tag="tofa:images/posters/aaa.jpg")) == 81564
    assert session.made("HEAD", "/cache/images/posters/aaa.jpg")[0]["headers"] == {"Accept": "*/*"}  # the image route refuses a JSON-only request
    assert client.poster_image_size(item("movie", "m2", image_tag="")) is None
    assert client.poster_image_size(item("movie", "m3", image_tag="tofa:images/posters/gone.jpg")) is None


def test_find_by_ids_narrows_a_title_search_by_tmdb(monkeypatch):
    other = {**MOVIE, "id": "m2", "title": "Fast Five", "tmdb_id": 51497, "provider_ids": [{"provider": "tmdb", "provider_id": "51497"}]}
    client, session = make_client(monkeypatch, library_routes([MOVIE, other]))
    found = client.find_by_provider_ids({"tmdb": "584"}, "movie", title="Fast")
    assert [i.item_id for i in found] == ["m1"] and found[0].library_key == "srv1:lib-m"
    assert session.made("GET", "/api/v1/media")[0]["params"]["q"] == "Fast"
    assert session.made("POST", "/api/v1/media/batch")[0]["json"]["ids"] == ["m1"]


def test_find_by_ids_walks_the_file_listing_when_the_title_misses(monkeypatch):
    pages = {
        None: {"items": [{"media_id": "s0", "tvdb_id": "1", "tmdb_id": 2}], "next_after": "c1"},
        "c1": {"items": [{"media_id": "s1", "tvdb_id": "383203", "tmdb_id": 97546}, {"media_id": "s1", "tvdb_id": "383203"}], "next_after": None},
    }
    client, session = make_client(monkeypatch, {
        "GET /api/v1/media": {"items": [], "total_pages": 1},
        "GET /api/v1/media/files": lambda call: pages[call["params"].get("after")],
        "POST /api/v1/media/batch": _batch([SHOW]),
    })
    found = client.find_by_provider_ids({"tvdb": "383203"}, "show", title="Wrong Name")
    assert [i.item_id for i in found] == ["s1"] and found[0].library_name == "TV"
    assert {c["params"]["library_id"] for c in session.made("GET", "/api/v1/media/files")} == {"lib-t"}  # show libraries only
    assert session.made("POST", "/api/v1/media/batch")[-1]["json"]["ids"] == ["s1"]


def test_collections_and_their_members(monkeypatch):
    client, _ = make_client(monkeypatch, {
        "GET /api/v1/collections": {"collections": [{"id": "9485", "name": "The Fast and the Furious Collection", "kind": "franchise",
                                                     "tmdb_collection_id": 9485, "item_count": 2, "poster_url": "images/cloud/c.jpg"}]},
        "GET /api/v1/collections/9485": {"items": [{"tmdb_id": 584, "local_media_id": "m1", "in_library": True}, {"tmdb_id": 9799, "local_media_id": None}]},
        "GET /api/v1/collections/custom": {"collections": [], "containing": []},
        "POST /api/v1/media/batch": _batch([MOVIE]),
    })
    [collection] = client.get_collections()
    assert collection.item_type == "collection" and collection.provider_ids == {"tmdb": "9485"}
    assert collection.library_key == "srv1:collections" and collection.thumb_path == "/cache/images/cloud/c.jpg"
    assert collection.image_tag == "tofa:images/cloud/c.jpg"
    assert [i.item_id for i in client.get_collection_items(collection)] == ["m1"]
    assert client.collected_item_ids("lib-m") == {"m1"}
    assert [c.item_id for c in client.find_by_provider_ids({}, "collection", title="the fast and the furious collection")] == ["9485"]


MADE_ID = "50000000-0000-0000-0000-000000000000"


def test_universes_and_collections_someone_made_are_listed_too(monkeypatch):
    """Tofa's default list holds its TMDB franchises only. Its universes come when asked for,
    and a collection someone made on the server sits in a list of its own, with a UUID."""
    made = {"id": MADE_ID, "name": "Christmas Movies", "item_count": 1, "poster_path": None, "poster_paths": ["images/posters/member.jpg"]}
    client, session = make_client(monkeypatch, {
        "GET /api/v1/collections": {"collections": [
            {"id": "9485", "name": "The Fast and the Furious Collection", "kind": "franchise", "tmdb_collection_id": 9485, "poster_url": "images/cloud/c.jpg"},
            {"id": "marvel-cinematic-universe", "name": "Marvel Cinematic Universe", "kind": "curated", "poster_url": "images/cloud/mcu.jpg"},
        ]},
        "GET /api/v1/collections/custom": {"collections": [made], "containing": []},
        f"GET /api/v1/collections/custom/{MADE_ID}": {**made, "poster_path": "images/posters/manual-7.jpg", "items": [{"id": "m1", "title": "2 Fast 2 Furious"}]},
        "POST /api/v1/media/batch": lambda call: [MOVIE] if call["json"]["ids"] == ["m1"] else [],
    })
    franchise, universe, christmas = client.get_collections()
    assert session.made("GET", "/api/v1/collections")[0]["params"] == {"curated": "true"}
    assert [(c.item_id, c.title) for c in (franchise, universe, christmas)] == [
        ("9485", "The Fast and the Furious Collection"), ("marvel-cinematic-universe", "Marvel Cinematic Universe"), (MADE_ID, "Christmas Movies")]
    assert christmas.item_type == "collection" and christmas.library_key == "srv1:collections"
    assert christmas.image_tag == "" and christmas.thumb_path is None  # no poster of its own yet: its members' posters are not one
    assert [i.item_id for i in client.get_collection_items(christmas)] == ["m1"]

    after_upload = client.get_item(MADE_ID)  # a UUID that is no title, season or episode
    assert (after_upload.item_type, after_upload.title, after_upload.image_tag) == ("collection", "Christmas Movies", "tofa:images/posters/manual-7.jpg")
    assert client.get_item("60000000-0000-0000-0000-000000000000") is None and client.failed_requests == 0


def test_a_server_item_only_takes_the_images_tofa_has_for_it(monkeypatch):
    client, _ = make_client(monkeypatch)
    collection, movie = item("collection", "9485"), item("movie", "m1")
    season, episode = item("season", "se1", parent_id="s1", index=1), item("episode", "e1", show_id="s1")
    assert [k for k in ("poster", "background", "logo") if client.takes_image(collection, k)] == ["poster", "background"]  # no collection logo
    assert [k for k in ("poster", "background", "logo") if client.takes_image(movie, k)] == ["poster", "background", "logo"]
    assert [k for k in ("poster", "background", "logo") if client.takes_image(season, k)] == ["poster"]
    assert client.takes_image(episode, "poster") and not client.takes_image(episode, "logo")


def test_uploads_go_to_the_right_place(monkeypatch, tmp_path):
    image = tmp_path / "art.png"
    image.write_bytes(b"png-bytes")
    ok = {"status": "ok", "path": "images/posters/manual-1.png"}
    client, session = make_client(monkeypatch, {
        "POST /api/v1/media/m1/artwork/upload": ok, "POST /api/v1/media/s1/artwork/upload": ok,
        "PUT /api/v1/collections/9485/artwork/backdrop": {"path": "x"},
    })
    assert client.upload_image(item("movie", "m1"), IMAGE_KIND_LOGO, str(image))
    assert client.upload_image(item("season", "se1", parent_id="s1", index=1), IMAGE_KIND_POSTER, str(image))
    assert client.upload_image(item("episode", "e1", show_id="s1"), IMAGE_KIND_POSTER, str(image))
    assert client.upload_image(item("collection", "9485"), IMAGE_KIND_BACKGROUND, str(image))
    movie_call = session.made("POST", "/api/v1/media/m1/artwork/upload")[0]
    assert movie_call["params"] == {"type": "logo", "replace": "true"}
    assert movie_call["files"]["file"] == ("art.png", b"png-bytes", "image/png")
    assert [c["params"] for c in session.made("POST", "/api/v1/media/s1/artwork/upload")] == [
        {"type": "poster", "season_number": 1, "replace": "true"}, {"type": "still", "episode_id": "e1", "replace": "true"}]
    assert len(session.made("PUT", "/api/v1/collections/9485/artwork/backdrop")) == 1


def test_unsupported_images_are_skipped_without_a_request(monkeypatch, tmp_path):
    image = tmp_path / "art.jpg"
    image.write_bytes(b"x")
    client, session = make_client(monkeypatch)
    before = len(session.calls)
    assert not client.upload_image(item("movie", "m1"), IMAGE_KIND_SQUAREART, str(image))
    assert not client.upload_image(item("season", "se1", parent_id="s1", index=1), IMAGE_KIND_BACKGROUND, str(image))
    assert not client.upload_image(item("collection", "9485"), IMAGE_KIND_LOGO, str(image))
    assert len(session.calls) == before


def test_reset_unlocks_and_refreshes_an_image_picked_on_the_server(monkeypatch):
    looks = iter(["r1", "r1", "r1", "r1", "r2"])  # Tofa answers the refresh at once and finishes it a moment later
    client, session = make_client(monkeypatch, {
        "GET /api/v1/media/s1": SHOW, "POST /api/v1/media/s1/unlock": {"locked_fields": []}, "POST /api/v1/media/s1/refresh": {"status": "refresh_started"},
        "GET /api/v1/media/s1/refresh-status": lambda call: {"last_refresh": {"id": next(looks)}, "history": []},
    })
    already = set()
    done = client.reset_images(item("show", "s1"), [IMAGE_KIND_POSTER, IMAGE_KIND_LOGO, IMAGE_KIND_SQUAREART], already=already)
    assert done == {IMAGE_KIND_POSTER: True, IMAGE_KIND_LOGO: True, IMAGE_KIND_SQUAREART: False}
    assert already == {IMAGE_KIND_LOGO}  # its logo was Tofa's own already
    assert session.made("DELETE", "/api/v1/media/s1/artwork")[0]["params"] == {"path": "images/posters/bbb.jpg"}  # no upload of ours: not found
    assert session.made("POST", "/api/v1/media/s1/unlock")[0]["json"] == {"fields": ["poster_path"]}
    assert len(session.made("POST", "/api/v1/media/s1/refresh")) == 1
    assert len(session.made("GET", "/api/v1/media/s1/refresh-status")) == 5  # waited until the refresh was done
    assert client._title_lock("s1") is client._title_lock("s1") is not client._title_lock("s2")


def test_a_season_reset_waits_for_its_shows_refresh(monkeypatch):
    """Tofa writes a show's seasons back as they were when its refresh started, so a season's
    image set meanwhile is lost: the season waits its turn."""
    import threading

    order = []
    started, release = threading.Event(), threading.Event()

    def status(call):
        if not started.is_set():
            return {"last_refresh": {"id": "r1"}}
        release.wait(5)
        if not order:
            order.append("refresh done")
        return {"last_refresh": {"id": "r2"}}

    def refresh(call):
        started.set()
        return {"status": "refresh_started"}

    def delete(call):
        if "season_number" not in call["params"]:
            return FakeResponse(status_code=404)  # the show's poster was picked on the server, not uploaded
        order.append("season upload deleted")
        return {"removed": 1, "refreshing": 0}

    candidates = {"candidates": [
        {"image_type": "poster", "source": "upload", "path": "images/posters/manual-9.jpg", "selected": True},
        {"image_type": "poster", "source": "online", "url": "https://img/primary.jpg", "is_primary": True},
    ]}
    client, _ = make_client(monkeypatch, {
        "GET /api/v1/media/s1": SHOW, "POST /api/v1/media/s1/unlock": {"locked_fields": []}, "POST /api/v1/media/s1/refresh": refresh,
        "GET /api/v1/media/s1/refresh-status": status, "GET /api/v1/media/s1/artwork": candidates, "DELETE /api/v1/media/s1/artwork": delete,
    })
    show_reset = threading.Thread(target=lambda: client.reset_images(item("show", "s1"), [IMAGE_KIND_POSTER]))
    show_reset.start()
    assert started.wait(5)
    season_reset = threading.Thread(target=lambda: client.reset_images(item("season", "se1", parent_id="s1", index=1), [IMAGE_KIND_POSTER]))
    season_reset.start()
    season_reset.join(0.3)
    assert season_reset.is_alive() and order == []  # held back while the show refreshes
    release.set()
    show_reset.join(5)
    season_reset.join(5)
    assert order == ["refresh done", "season upload deleted"]


def test_reset_leaves_an_unlocked_title_alone(monkeypatch):
    client, session = make_client(monkeypatch, {"GET /api/v1/media/m1": MOVIE})
    already = set()
    assert client.reset_images(item("movie", "m1"), [IMAGE_KIND_POSTER], already=already) == {IMAGE_KIND_POSTER: True}
    assert already == {IMAGE_KIND_POSTER} and not session.made("POST", "/api/v1/media/m1/refresh")


def test_reset_deletes_an_upload_and_waits_for_tofas_own_image(monkeypatch):
    """Tofa notes its refresh before it has fetched its own image: the reset waits for the image."""
    movie = {**MOVIE, "poster_path": "images/posters/manual-1.jpg", "locked_fields": ["poster_path"]}
    looks = iter(["r1", "r1", "r2"])
    own = {"image_type": "poster", "source": "online", "url": "https://img/primary.jpg", "is_primary": True}
    choices = iter([[own], [{**own, "selected": True}]])  # not shown yet, then shown
    client, session = make_client(monkeypatch, {
        "GET /api/v1/media/m1": movie,
        "DELETE /api/v1/media/m1/artwork": {"removed": 1, "files_deleted": 1, "titles": 1, "refreshing": 1},
        "GET /api/v1/media/m1/refresh-status": lambda call: {"last_refresh": {"id": next(looks)}},
        "GET /api/v1/media/m1/artwork": lambda call: {"candidates": next(choices)},
    })
    already = set()
    assert client.reset_images(item("movie", "m1"), [IMAGE_KIND_POSTER], already=already) == {IMAGE_KIND_POSTER: True}
    assert session.made("DELETE", "/api/v1/media/m1/artwork")[0]["params"] == {"path": "images/posters/manual-1.jpg"}
    assert len(session.made("GET", "/api/v1/media/m1/artwork")) == 2 and not already
    assert not session.made("POST", "/api/v1/media/m1/unlock") and not session.made("POST", "/api/v1/media/m1/refresh")


def test_season_reset_deletes_the_upload_it_shows(monkeypatch):
    upload = {"image_type": "poster", "source": "upload", "path": "images/posters/manual-9.jpg", "selected": True}
    own = {"image_type": "poster", "source": "online", "url": "https://img/primary.jpg", "is_primary": True}
    choices = iter([[upload, own], [own], [{**own, "selected": True}]])
    looks = iter(["r1", "r2"])
    client, session = make_client(monkeypatch, {
        "GET /api/v1/media/s1/artwork": lambda call: {"candidates": next(choices)},
        "DELETE /api/v1/media/s1/artwork": {"removed": 1, "refreshing": 1},
        "GET /api/v1/media/s1/refresh-status": lambda call: {"last_refresh": {"id": next(looks)}},
    })
    assert client.reset_images(item("season", "se1", parent_id="s1", index=1), [IMAGE_KIND_POSTER]) == {IMAGE_KIND_POSTER: True}
    assert session.made("DELETE", "/api/v1/media/s1/artwork")[0]["params"] == {"path": "images/posters/manual-9.jpg", "season_number": 1}
    assert not session.made("POST", "/api/v1/media/s1/artwork")  # nothing chosen: Tofa's own came back by itself


def test_card_reset_deletes_the_upload_it_shows(monkeypatch):
    stills = {"candidates": [
        {"image_type": "still", "source": "upload", "path": "images/stills/manual-1.jpg", "selected": True},
        {"image_type": "still", "source": "provider", "path": "images/stills/prov.jpg"},
    ]}
    client, session = make_client(monkeypatch, {
        "GET /api/v1/media/s1/artwork": stills, "DELETE /api/v1/media/s1/artwork": {"removed": 1, "refreshing": 0},
    })
    before = len(session.calls)
    assert client.reset_images(item("episode", "e1", show_id="s1"), [IMAGE_KIND_POSTER]) == {IMAGE_KIND_POSTER: True}
    assert session.made("DELETE", "/api/v1/media/s1/artwork")[0]["params"] == {"path": "images/stills/manual-1.jpg", "episode_id": "e1"}
    assert len(session.calls) == before + 2  # its choices and the delete: a still comes back without a refresh


def test_season_reset_chooses_the_provider_poster_where_the_upload_cannot_be_deleted(monkeypatch):
    candidates = {"candidates": [
        {"image_type": "poster", "source": "upload", "path": "images/posters/manual-9.jpg", "selected": True},
        {"image_type": "poster", "source": "online", "url": "https://img/other.jpg", "is_primary": False},
        {"image_type": "poster", "source": "online", "url": "https://img/primary.jpg", "is_primary": True},
    ]}
    client, session = make_client(monkeypatch, {"GET /api/v1/media/s1/artwork": candidates, "POST /api/v1/media/s1/artwork": {"status": "ok"}})
    season = item("season", "se1", parent_id="s1", index=1)
    assert client.reset_images(season, [IMAGE_KIND_POSTER]) == {IMAGE_KIND_POSTER: True}
    assert session.made("GET", "/api/v1/media/s1/artwork")[0]["params"] == {"type": "poster", "season_number": 1}
    assert len(session.made("DELETE", "/api/v1/media/s1/artwork")) == 1
    assert session.made("POST", "/api/v1/media/s1/artwork")[0]["json"] == {"image_type": "poster", "season_number": 1, "url": "https://img/primary.jpg"}
    assert client.selected_image_key(season, IMAGE_KIND_POSTER) == "images/posters/manual-9.jpg"


def test_season_reset_leaves_a_provider_poster_alone(monkeypatch):
    candidates = {"candidates": [{"image_type": "poster", "source": "online", "url": "https://img/primary.jpg", "is_primary": True, "selected": True}]}
    client, session = make_client(monkeypatch, {"GET /api/v1/media/s1/artwork": candidates})
    already = set()
    assert client.reset_images(item("season", "se1", parent_id="s1", index=1), [IMAGE_KIND_POSTER], already=already) == {IMAGE_KIND_POSTER: True}
    assert already == {IMAGE_KIND_POSTER} and not session.made("POST", "/api/v1/media/s1/artwork")


def test_collection_reset_deletes_its_artwork(monkeypatch):
    client, session = make_client(monkeypatch, {"DELETE /api/v1/collections/9485/artwork/poster": FakeResponse(status_code=204)})
    assert client.reset_images(item("collection", "9485"), [IMAGE_KIND_POSTER, IMAGE_KIND_LOGO]) == {IMAGE_KIND_POSTER: True, IMAGE_KIND_LOGO: False}
    assert len(session.made("DELETE", "/api/v1/collections/9485/artwork/poster")) == 1


def test_library_media_reads_what_the_overlays_need(monkeypatch):
    client, _ = make_client(monkeypatch, library_routes([MOVIE]))
    [entry] = client.library_media("lib-m")["m1"]
    assert entry["resolution"] == "4k" and entry["hdr"] and entry["dovi"]
    assert entry["width"] == 3840 and entry["height"] == 1600 and entry["aspect"] == 2.4
    assert entry["video_codec"] == "hevc" and entry["channels"] == 6 and entry["minutes"] == 108 and entry["bitrate"] == 12
    assert entry["audio_titles"] == ["English 5.1", "EAC3 Atmos"]
    assert entry["audio_languages"] == ["eng"] and entry["subtitle_languages"] == ["spa", "eng"]


def test_an_episode_file_counts_for_its_show_and_season(monkeypatch):
    client, _ = make_client(monkeypatch, {**library_routes([SHOW]), "GET /api/v1/media/s1": SHOW})
    media = client.library_media("lib-t")
    assert set(media) == {"s1", "se1", "e1"} and media["s1"] == media["se1"] == media["e1"]
    assert media["e1"][0]["resolution"] == "1080"
    assert len(client.item_media(item("season", "se1", parent_id="s1", index=1))) == 1
    assert client.item_media(item("season", "se4", parent_id="s1", index=4)) == []


def test_field_values_and_lookups_come_from_the_titles(monkeypatch):
    client, _ = make_client(monkeypatch, library_routes([SHOW]))
    assert client.field_values("genre", "lib-t") == ["Comedy"] and client.field_values("studio", "lib-t") == ["Apple"]
    assert client.field_values("label", "lib-t") == []
    assert [i.item_id for i in client.find_by_field("genre", "comedy", "lib-t")] == ["s1"]
    assert client.find_by_field("label", "Overlay", "lib-t") == []


def test_server_poster_prefers_the_named_address(monkeypatch):
    candidates = {"candidates": [{"image_type": "poster", "source": "online", "url": "https://img/primary.jpg", "is_primary": True}]}
    client, _ = make_client(monkeypatch, {"GET /api/v1/media/m1/artwork": candidates})
    monkeypatch.setattr(client, "_download", lambda url: b"old" if url == "https://img/kept.jpg" else b"new")
    assert client.server_poster(item("movie", "m1"), "https://img/kept.jpg") == ("https://img/kept.jpg", b"old")
    assert client.server_poster(item("movie", "m1")) == ("https://img/primary.jpg", b"new")


def test_an_episode_card_is_read_from_tofas_own_store(monkeypatch):
    """An episode's stills come with a path, not an address: the card Tofa shows is the clean
    source, and an upload never is (it may be our own badged card)."""
    stills = {"candidates": [
        {"image_type": "still", "source": "upload", "path": "images/stills/manual-1.jpg", "selected": True},
        {"image_type": "still", "source": "provider", "path": "images/stills/prov.jpg", "selected": False},
    ]}
    client, session = make_client(monkeypatch, {
        "GET /api/v1/media/s1/artwork": stills, "POST /api/v1/media/s1/artwork": {"status": "ok"},
        "GET /cache/images/stills/prov.jpg": FakeResponse(json_data=None, status_code=200),
    })
    session.routes["GET /cache/images/stills/prov.jpg"].content = b"still-bytes"
    episode = item("episode", "e1", show_id="s1")

    assert client.server_poster(episode) == ("images/stills/prov.jpg", b"still-bytes")
    asked = session.made("GET", "/cache/images/stills/prov.jpg")[0]
    assert asked["headers"] == {"Accept": "*/*"} and session.made("GET", "/api/v1/media/s1/artwork")[0]["params"] == {"type": "still", "episode_id": "e1"}
    assert client.server_poster(episode, "images/stills/prov.jpg") == ("images/stills/prov.jpg", b"still-bytes")  # the same card again, by its path
    assert client.server_poster(episode, "images/stills/gone.jpg") == ("images/stills/prov.jpg", b"still-bytes")  # that one is gone: Tofa's own

    assert client.restore_server_poster(episode, "images/stills/prov.jpg")  # the upload cannot be deleted here: the card is chosen
    assert session.made("POST", "/api/v1/media/s1/artwork")[0]["json"] == {"image_type": "still", "episode_id": "e1", "path": "images/stills/prov.jpg"}


def test_putting_tofas_own_poster_back_deletes_our_upload(monkeypatch):
    """Nothing of ours is left listed, and nothing is chosen: Tofa shows the recorded poster by itself."""
    upload = {"image_type": "poster", "source": "upload", "path": "images/posters/manual-1.jpg", "selected": True}
    own = {"image_type": "poster", "source": "online", "url": "https://img/primary.jpg", "is_primary": True}
    choices = iter([[upload, own], [{**own, "selected": True}], [{**own, "selected": True}]])
    looks = iter(["r1", "r2"])
    client, session = make_client(monkeypatch, {
        "GET /api/v1/media/m1/artwork": lambda call: {"candidates": next(choices)},
        "DELETE /api/v1/media/m1/artwork": {"removed": 1, "refreshing": 1},
        "GET /api/v1/media/m1/refresh-status": lambda call: {"last_refresh": {"id": next(looks)}},
        "POST /api/v1/media/m1/artwork": {"status": "ok"},
    })
    assert client.restore_server_poster(item("movie", "m1"), "https://img/primary.jpg")
    assert session.made("DELETE", "/api/v1/media/m1/artwork")[0]["params"] == {"path": "images/posters/manual-1.jpg"}
    assert not session.made("POST", "/api/v1/media/m1/artwork") and not session.made("POST", "/api/v1/media/m1/unlock")


def test_a_poster_picked_on_the_server_is_chosen_again_once_our_upload_is_gone(monkeypatch):
    upload = {"image_type": "poster", "source": "upload", "path": "images/posters/manual-1.jpg", "selected": True}
    picked = {"image_type": "poster", "source": "manual", "path": "images/posters/picked.jpg"}
    own = {"image_type": "poster", "source": "online", "url": "https://img/primary.jpg", "is_primary": True}
    choices = iter([[upload, picked, own], [picked, {**own, "selected": True}], [picked, {**own, "selected": True}]])
    looks = iter(["r1", "r2"])
    client, session = make_client(monkeypatch, {
        "GET /api/v1/media/s1/artwork": lambda call: {"candidates": next(choices)},
        "DELETE /api/v1/media/s1/artwork": {"removed": 1, "refreshing": 1},
        "GET /api/v1/media/s1/refresh-status": lambda call: {"last_refresh": {"id": next(looks)}},
        "POST /api/v1/media/s1/artwork": {"status": "ok"},
    })
    assert client.restore_server_poster(item("season", "se1", parent_id="s1", index=1), "images/posters/picked.jpg")
    assert session.made("DELETE", "/api/v1/media/s1/artwork")[0]["params"] == {"path": "images/posters/manual-1.jpg", "season_number": 1}
    assert session.made("POST", "/api/v1/media/s1/artwork")[0]["json"] == {"image_type": "poster", "season_number": 1, "path": "images/posters/picked.jpg"}


def test_a_frame_is_chosen_again_when_tofa_shows_nothing_once_our_upload_is_gone(monkeypatch):
    upload = {"image_type": "still", "source": "upload", "path": "images/stills/manual-1.jpg", "selected": True}
    frame = {"image_type": "still", "source": "generated", "path": "images/stills/generated-1.jpg"}
    choices = iter([[upload, frame], [frame]])
    client, session = make_client(monkeypatch, {
        "GET /api/v1/media/s1/artwork": lambda call: {"candidates": next(choices)},
        "DELETE /api/v1/media/s1/artwork": {"removed": 1, "refreshing": 0},
        "POST /api/v1/media/s1/artwork": {"status": "ok"},
    })
    assert client.restore_server_poster(item("episode", "e1", show_id="s1"), "images/stills/generated-1.jpg")
    assert session.made("DELETE", "/api/v1/media/s1/artwork")[0]["params"] == {"path": "images/stills/manual-1.jpg", "episode_id": "e1"}
    assert session.made("POST", "/api/v1/media/s1/artwork")[0]["json"] == {"image_type": "still", "episode_id": "e1", "path": "images/stills/generated-1.jpg"}


def test_the_recorded_poster_is_chosen_where_tofa_shows_no_upload(monkeypatch):
    shown = {"image_type": "poster", "source": "online", "url": "https://img/other.jpg", "selected": True}
    client, session = make_client(monkeypatch, {
        "GET /api/v1/media/m1/artwork": {"candidates": [shown]}, "POST /api/v1/media/m1/artwork": {"status": "ok"},
    })
    assert client.restore_server_poster(item("movie", "m1"), "https://img/primary.jpg")
    assert not session.made("DELETE", "/api/v1/media/m1/artwork")
    assert session.made("POST", "/api/v1/media/m1/artwork")[0]["json"] == {"image_type": "poster", "url": "https://img/primary.jpg"}


def test_the_image_tofa_shows_is_its_own_unless_it_is_an_upload(monkeypatch):
    client, _ = make_client(monkeypatch)
    primary = {"source": "online", "url": "https://img/primary.jpg", "is_primary": True}
    other = {"source": "online", "url": "https://img/other.jpg"}
    picked = {"source": "manual", "path": "images/posters/picked.jpg", "selected": True}
    upload = {"source": "upload", "path": "images/posters/manual-1.jpg", "selected": True}
    assert client._own_candidate([other, primary, picked]) is picked  # what the server shows
    assert client._own_candidate([upload, other, primary]) is primary  # an upload is shown: its primary provider image
    assert client._own_candidate([upload, other]) is other
    assert client._own_candidate([upload]) is None and client._own_candidate([]) is None


def test_a_frame_cut_from_the_video_is_the_clean_card_only_when_asked_for(monkeypatch):
    """Like a Plex video frame: an episode with nothing else has no image of its own to badge, unless frames are asked for."""
    frame = {"image_type": "still", "source": "generated", "path": "images/stills/generated-1.jpg", "selected": True}
    provider = {"image_type": "still", "source": "provider", "path": "images/stills/prov.jpg"}
    choices = {"candidates": [frame]}
    client, session = make_client(monkeypatch, {
        "GET /api/v1/media/s1/artwork": lambda call: choices,
        "GET /cache/images/stills/prov.jpg": FakeResponse(json_data=None, status_code=200),
        "GET /cache/images/stills/generated-1.jpg": FakeResponse(json_data=None, status_code=200),
    })
    episode = item("episode", "e1", show_id="s1")
    assert client.is_video_frame("images/stills/generated-1.jpg") and not client.is_video_frame("images/stills/prov.jpg")
    assert not client.is_video_frame("images/stills/manual-1.jpg") and not client.is_video_frame("")
    assert client.server_poster(episode) is None and client.server_poster(episode, "images/stills/generated-1.jpg") is None
    assert not session.made("GET", "/cache/images/stills/generated-1.jpg")  # the frame is not even read
    assert client.server_poster(episode, frame=True) == ("images/stills/generated-1.jpg", b"x")
    upload = {"image_type": "still", "source": "upload", "path": "images/stills/manual-1.jpg", "selected": True}
    choices["candidates"] = [upload, {**frame, "selected": False}]  # a badge of ours is shown over it: the frame is read again by its path
    assert client.server_poster(episode, "images/stills/generated-1.jpg", frame=True)[0] == "images/stills/generated-1.jpg"

    choices["candidates"] = [frame, provider]  # Tofa has an image of its own as well: that one is the source
    assert client.server_poster(episode, "images/stills/generated-1.jpg")[0] == "images/stills/prov.jpg"
    assert client.server_poster(episode, "images/stills/generated-1.jpg", frame=True)[0] == "images/stills/prov.jpg"
    already = set()  # a frame is not an upload: a reset leaves it
    assert client.reset_images(episode, [IMAGE_KIND_POSTER], already=already) == {IMAGE_KIND_POSTER: True} and already == {IMAGE_KIND_POSTER}


def test_image_url_resizes_title_artwork_only(monkeypatch):
    client, _ = make_client(monkeypatch)
    assert client.image_url(item("movie", "m1", thumb_path="/api/v1/artwork/m1/poster"), 240) == "/api/v1/artwork/m1/poster?w=240"
    assert client.image_url(item("season", "se1", thumb_path="/cache/images/posters/se1.jpg"), 240) == "/cache/images/posters/se1.jpg"
    assert client.image_url(item("movie", "m2")) is None


def test_the_shared_tag_helpers_read_a_tofa_item(monkeypatch):
    from services.server_posters import is_image_tag, poster_key, stable_poster_key

    client, _ = make_client(monkeypatch, library_routes([MOVIE]))
    [movie] = client.get_library_items("lib-m")
    assert poster_key(movie) == stable_poster_key(movie) == "tofa:images/posters/aaa.jpg" and is_image_tag(poster_key(movie))
    bare = item("movie", "m9", native={}, image_tag="")
    assert poster_key(bare) == "" and not is_image_tag("/library/metadata/1/thumb/2")
    jellyfin = item("movie", "j1", native={"ImageTags": {"Primary": "abc"}})
    assert poster_key(jellyfin) == "jf:abc" and is_image_tag("jf:abc")
    assert poster_key(item("movie", "p1", thumb_path="/library/metadata/1/thumb/2")) == "/library/metadata/1/thumb/2"
