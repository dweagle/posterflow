from datetime import datetime
from types import SimpleNamespace
from xml.etree.ElementTree import Element, SubElement

import pytest

from util.media_server.plex import NO_IMAGE_SELECTED, PlexClient, extract_provider_ids
from util.media_server.types import (
    IMAGE_KIND_BACKGROUND,
    IMAGE_KIND_LOGO,
    IMAGE_KIND_POSTER,
    IMAGE_KIND_SQUAREART,
    MediaServerItem,
)


class FakeGuid:
    def __init__(self, guid_id):
        self.id = guid_id


class FakeLabel:
    def __init__(self, tag):
        self.tag = tag


class FakeItem:
    def __init__(self, **attrs):
        for key, value in attrs.items():
            setattr(self, key, value)

    def matches(self, agent=None, title=None, **kwargs):
        # Plex's match endpoint: "tmdb-949" → the plex:// guid of the item carrying that id
        wanted = str(title or "").replace("-", "://", 1)
        section_items = getattr(getattr(self, "_section", None), "items", [])
        hits = [i for i in section_items if wanted in [g.id for g in getattr(i, "guids", [])]]
        return [FakeItem(guid=getattr(i, "guid", "")) for i in hits]


class FakeSection:
    def __init__(self, key, title, section_type, items=None, collections=None):
        self.key = key
        self.title = title
        self.type = section_type
        self.items = items or []
        self.collections_list = collections or []
        self.search_calls = []
        self.choices = {}  # field → the names the library has, beside its labels
        for item in self.items:
            item._section = self

    def collections(self):
        return self.collections_list

    def listFilterChoices(self, field, libtype=None):
        # Like Plex: a choice per name there is, each with a key of its own (a tag's id).
        rows = self.collections_list if libtype == "collection" else self.items
        names = dict.fromkeys(lab.tag for row in rows for lab in getattr(row, "labels", [])) if field == "label" else self.choices.get(field, [])
        return [SimpleNamespace(key=f"id-{name}", title=name) for name in names]

    def search(self, libtype=None, guid=None, title=None, label=None, container_start=0, maxresults=None, **kwargs):
        named = lambda v: v.title if isinstance(v, SimpleNamespace) else v  # noqa: E731  (a filter choice, as the client passes it)
        label, kwargs = named(label), {k: named(v) for k, v in kwargs.items()}
        self.search_calls.append({"libtype": libtype, "label": label, "container_start": container_start, "maxresults": maxresults,
                                  **{k: v for k, v in kwargs.items() if k.startswith(("studio", "network"))}})
        if libtype == "collection":
            rows = list(self.collections_list)
        elif libtype == "season":
            rows = [season for show in self.items for season in getattr(show, "seasons_list", [])]
        else:
            rows = list(self.items)
        if guid is not None:
            # like Plex: only the primary guid is filterable, never the tmdb/tvdb/imdb Guid children
            rows = [i for i in rows if getattr(i, "guid", None) == guid]
        if title is not None:
            rows = [i for i in rows if getattr(i, "title", "") == title]
        if label is not None:
            rows = [i for i in rows if label in [lab.tag for lab in getattr(i, "labels", [])]]
        rows = rows[container_start:]
        return rows[:maxresults] if maxresults is not None else rows


class FakeLibrary:
    def __init__(self, sections):
        self._sections = sections

    def sections(self):
        return self._sections


class FakeSession:
    def post(self, *args, **kwargs):
        return None

    def put(self, *args, **kwargs):
        return None

    def delete(self, *args, **kwargs):
        return None


class FakeServer:
    def __init__(self, sections):
        self.machineIdentifier = "machine1"
        self.friendlyName = "Test Plex"
        self.version = "1.41.0"
        self.library = FakeLibrary(sections)
        self.calls = []  # (key, http method name, data)
        self.fetches = []  # keys asked for as lists of items
        self._session = FakeSession()

    def _all_raw(self):
        for section in self.library.sections():
            yield from section.items
            yield from section.collections_list
            for show in section.items:
                yield from getattr(show, "seasons_list", [])

    def _raw(self, rating_key):
        return next((i for i in self._all_raw() if str(getattr(i, "ratingKey", "")) == str(rating_key)), None)

    def query(self, key, method=None, data=None, headers=None, params=None):
        self.calls.append((key, getattr(method, "__name__", None), data))
        root = Element("MediaContainer")
        if method is None and key.startswith("/library/metadata/") and "/" not in key[len("/library/metadata/"):]:
            for rating_key in key[len("/library/metadata/"):].split("?")[0].split(","):
                raw = self._raw(rating_key)
                if raw is None:
                    continue
                el = SubElement(root, "Directory", ratingKey=rating_key)
                # Full metadata carries Location; the fakes keep it apart from the listing row
                for path in getattr(raw, "full_locations", None) or []:
                    SubElement(el, "Location", path=str(path))
                for name in getattr(raw, "full_locked", None) or []:
                    SubElement(el, "Field", name=name, locked="1")
                for tag in getattr(raw, "full_labels", None) or []:
                    SubElement(el, "Label", tag=tag)
        return root

    def fetchItems(self, key, cls=None, **kwargs):
        self.fetches.append(key)
        if key.startswith("/library/collections/"):
            raw = self._raw(key.split("/")[3])
            return list(getattr(raw, "members", []) or [])
        if key.startswith("/library/all?id="):
            raw = self._raw(key.split("id=")[1].split("&")[0])
            return [raw] if raw is not None else []
        prefix = "/library/metadata/"
        if key.startswith(prefix) and "/children" in key:
            raw = self._raw(key[len(prefix):].split("/")[0])
            return list(getattr(raw, "seasons_list", []) or [])
        return []

    def search(self, query, mediatype=None, limit=None):
        results = []
        for section in self.library.sections():
            results.extend(i for i in section.items if query.lower() in getattr(i, "title", "").lower())
        return results


def make_client(sections):
    return PlexClient("http://plex.local", "token", server=FakeServer(sections))


def test_collected_item_ids_are_the_listing_rows_that_name_a_collection():
    client = make_client([FakeSection(1, "Movies", "movie")])
    asked = []

    def query(key, **kwargs):
        asked.append(key)
        root = Element("MediaContainer")
        if "Container-Start=0&" in key:
            SubElement(SubElement(root, "Video", ratingKey="10"), "Collection", tag="Pixar")
            SubElement(SubElement(root, "Video", ratingKey="11"), "Genre", tag="Action")
            SubElement(root, "Video", ratingKey="12")
        return root

    client.server.query = query
    assert client.collected_item_ids("1") == {"10"}
    assert asked[0].startswith("/library/sections/1/all?type=1&X-Plex-Container-Start=0")  # one plain listing
    assert client.collected_item_ids("99") == set()


def test_label_counts_say_how_many_movies_or_shows_of_the_library_carry_each_label():
    from types import SimpleNamespace

    section = FakeSection(1, "Movies", "movie")
    section.listFilterChoices = lambda name: [SimpleNamespace(key="11", title="Pixar"), SimpleNamespace(key="12", title="Kometa"), SimpleNamespace(key="13", title="")]
    client = make_client([section])
    asked = []

    def query(key, **kwargs):
        asked.append(key)
        return Element("MediaContainer", totalSize="31" if "label=11" in key else "0", size="0")

    client.server.query = query
    assert client.label_counts("1") == {"Pixar": 31, "Kometa": 0}
    assert asked == ["/library/sections/1/all?type=1&label=11&X-Plex-Container-Start=0&X-Plex-Container-Size=0",
                     "/library/sections/1/all?type=1&label=12&X-Plex-Container-Start=0&X-Plex-Container-Size=0"]  # the count alone, no rows
    shows = FakeSection(2, "TV", "show")
    shows.listFilterChoices = lambda name: [SimpleNamespace(key="11", title="Pixar")]
    client = make_client([shows])
    client.server.query = query
    assert client.label_counts("2") == {"Pixar": 31} and "type=2" in asked[-1]
    assert client.label_counts("99") == {}  # no such library
    client.LABEL_COUNT_LIMIT = 0
    assert client.label_counts("2") is None  # too many to count one by one: the list is offered as it is


def test_an_episodes_own_labels_are_asked_for_past_plexs_filter_list():
    """Plex takes labels on episodes and filters by them, but names no such filter for episodes."""
    shows = FakeSection(2, "TV", "show")
    shows.listFilterChoices = None  # plexapi refuses a label filter for episodes: it is never asked
    client = make_client([FakeSection(1, "Movies", "movie"), shows])
    asked = []

    def query(key, **kwargs):
        asked.append(key)
        root = Element("MediaContainer")
        if key == "/library/sections/2/label?type=4":
            SubElement(root, "Directory", key="28157", title="Season Finale")
            SubElement(root, "Directory", key="77", title="2024")
            SubElement(root, "Directory", key="", title="No id")
        elif "/all?type=4&label=28157&X-Plex-Container-Start=0&X-Plex-Container-Size=0" in key:
            root.set("totalSize", "12")
        elif "/all?type=4&label=28157&X-Plex-Container-Start=0&" in key:
            SubElement(root, "Video", ratingKey="301")
            SubElement(root, "Video", ratingKey="305")
        return root

    client.server.query = query
    assert client.episode_ids_with("label", " season finale ", "2") == {"301", "305"}
    assert asked == ["/library/sections/2/label?type=4", f"/library/sections/2/all?type=4&label=28157&X-Plex-Container-Start=0&X-Plex-Container-Size={client.LISTING_PAGE}"]
    # A label named like a number is asked for by its own id, never as the number.
    asked.clear()
    assert client.episode_ids_with("label", "2024", "2") == set() and asked[-1].startswith("/library/sections/2/all?type=4&label=77&")
    # No label of that name, a movie library, another field: nothing, and no listing.
    asked.clear()
    assert client.episode_ids_with("label", "Nope", "2") == set() and asked == ["/library/sections/2/label?type=4"]
    asked.clear()
    assert client.episode_ids_with("label", "Season Finale", "1") == set() and client.episode_ids_with("genre", "Drama", "2") == set() and asked == []
    assert client.field_values("episode_label", "2") == ["Season Finale", "2024"] and client.field_values("episode_label", "1") == []
    asked.clear()
    assert client.label_counts("2", episodes=True) == {"Season Finale": 12, "2024": 0}
    assert asked[1:] == ["/library/sections/2/all?type=4&label=28157&X-Plex-Container-Start=0&X-Plex-Container-Size=0",
                         "/library/sections/2/all?type=4&label=77&X-Plex-Container-Start=0&X-Plex-Container-Size=0"]
    assert client.label_counts("1", episodes=True) == {}  # a movie library has no episodes


def make_movie(**overrides):
    attrs = {
        "ratingKey": 101,
        "type": "movie",
        "title": "Heat",
        "year": 1995,
        "guids": [FakeGuid("tmdb://949"), FakeGuid("imdb://tt0113277")],
        "librarySectionID": 1,
        "librarySectionKey": "/library/sections/1",
        "librarySectionTitle": "Movies",
        "editionTitle": "Director's Cut",
        "locations": ["/movies/Heat (1995)/Heat.mkv"],
        "labels": [FakeLabel("Overlay")],
        "addedAt": datetime(2026, 1, 2, 3, 4, 5),
    }
    attrs.update(overrides)
    attrs.setdefault("guid", f"plex://movie/{attrs['ratingKey']}")
    return FakeItem(**attrs)


def test_extract_provider_ids_guids_and_attrs():
    item = FakeItem(guids=[FakeGuid("tmdb://949"), FakeGuid("junk")], imdbid="tt001", tvdbid=0)
    assert extract_provider_ids(item) == {"tmdb": "949", "imdb": "tt001"}


def test_extract_provider_ids_reads_legacy_agent_guids():
    # HAMA keys its TVDB-mapped shows in the legacy guid string and exposes no Guid children.
    hama = FakeItem(guids=[], guid="com.plexapp.agents.hama://tvdb-267440?lang=en")
    assert extract_provider_ids(hama) == {"tvdb": "267440"}
    assert extract_provider_ids(FakeItem(guids=[], guid="com.plexapp.agents.hama://tvdb2-267440?lang=en")) == {"tvdb": "267440"}
    assert extract_provider_ids(FakeItem(guids=[], guid="com.plexapp.agents.hama://tsdb-1429?lang=en")) == {"tmdb": "1429"}
    assert extract_provider_ids(FakeItem(guids=[], guid="com.plexapp.agents.hama://tmdb-949?lang=en")) == {"tmdb": "949"}
    assert extract_provider_ids(FakeItem(guids=[], guid="com.plexapp.agents.hama://imdb-tt0113277?lang=en")) == {"imdb": "tt0113277"}
    # AniDB-keyed HAMA shows have no TVDB equivalent in the guid; they stay id-less.
    assert extract_provider_ids(FakeItem(guids=[], guid="com.plexapp.agents.hama://anidb-10261?lang=en")) == {}
    # The retired first-party agents.
    assert extract_provider_ids(FakeItem(guids=[], guid="com.plexapp.agents.thetvdb://79126?lang=en")) == {"tvdb": "79126"}
    assert extract_provider_ids(FakeItem(guids=[], guid="com.plexapp.agents.themoviedb://949?lang=en")) == {"tmdb": "949"}
    assert extract_provider_ids(FakeItem(guids=[], guid="com.plexapp.agents.imdb://tt0113277?lang=en")) == {"imdb": "tt0113277"}
    # Modern and unmatched guids contribute nothing through this path.
    assert extract_provider_ids(FakeItem(guids=[], guid="plex://movie/5d7768274de0ee001fcc8cc8")) == {}
    assert extract_provider_ids(FakeItem(guids=[], guid="local://1234")) == {}
    assert extract_provider_ids(FakeItem(guids=[], guid="com.plexapp.agents.none://1234?lang=en")) == {}


def test_legacy_guid_never_overrides_a_modern_guid():
    item = FakeItem(guids=[FakeGuid("tvdb://999")], guid="com.plexapp.agents.thetvdb://79126?lang=en")
    assert extract_provider_ids(item) == {"tvdb": "999"}


def test_parse_item_uses_legacy_guid_for_provider_ids():
    client = make_client([])
    parsed = client._parse_item(make_movie(guids=[], guid="com.plexapp.agents.hama://tvdb-267440?lang=en"))
    assert parsed.provider_ids == {"tvdb": "267440"}


def test_parse_item_fields():
    client = make_client([])
    parsed = client._parse_item(make_movie())
    assert parsed.item_id == "101"
    assert parsed.item_type == "movie"
    assert parsed.provider_ids == {"tmdb": "949", "imdb": "tt0113277"}
    # librarySectionKey preferred over librarySectionID, same as _item_library_key
    assert parsed.library_key == "machine1:/library/sections/1"
    assert parsed.library_name == "Movies"
    assert parsed.edition_title == "Director's Cut"
    assert parsed.tags == ["Overlay"]
    assert parsed.added_at == "2026-01-02T03:04:05"
    assert parsed.original_title is None


def test_parse_item_carries_original_title():
    client = make_client([])
    parsed = client._parse_item(make_movie(title="Seven", originalTitle="Se7en"))
    assert parsed.title == "Seven" and parsed.original_title == "Se7en"
    assert client._parse_item(make_movie(originalTitle="")).original_title is None


def test_find_by_provider_ids_translates_external_id_to_plex_guid():
    movie = make_movie()
    other = make_movie(ratingKey=102, title="Heat", guids=[FakeGuid("tmdb://555")])
    section = FakeSection(1, "Movies", "movie", items=[movie, other])
    client = make_client([section, FakeSection(2, "TV", "show")])
    # The external id never hits Plex's guid filter directly; it goes through matches() first
    assert section.search(guid="tmdb://949") == []
    assert [m.item_id for m in client.find_by_provider_ids({"tmdb": "949"}, "movie")] == ["101"]
    assert [m.item_id for m in client.find_by_provider_ids({"imdb": "tt0113277"}, "movie")] == ["101"]
    assert client.find_by_provider_ids({"tmdb": "999"}, "movie") == []


def _row(loaded: bool) -> Element:
    # A library row as Plex delivers it: updatedAt appears once the item's details are loaded
    return Element("Video", type="movie", **({"updatedAt": "1794461217"} if loaded else {}))


def test_an_item_plex_is_still_loading_is_read_as_delivered():
    loading = make_movie(ratingKey=301, title="New", guids=[], _data=_row(False), _autoReload=True)
    ready = make_movie(ratingKey=302, title="New", _data=_row(True), _autoReload=True)
    section = FakeSection(1, "Movies", "movie", items=[loading, ready])
    client = make_client([section])

    found = {m.item_id: m for m in client.find_by_title("New", "movie")}

    # plexapi would refetch the item on its empty guid list; that fetch is what damages a loading item
    assert found["301"].loading and found["301"].native is None and loading._autoReload is False
    assert not found["302"].loading and found["302"].native is ready and ready._autoReload is True
    assert not any(key.startswith("/library/metadata/") for key, _method, _data in client.server.calls)


def test_the_id_search_holds_a_loading_item_it_finds_by_its_plex_guid():
    # The agent already matched the new item (plex:// guid) but its tmdb/imdb ids are not written yet
    ready = make_movie(ratingKey=302, guid="plex://movie/abc", _data=_row(True))
    loading = make_movie(ratingKey=301, guid="plex://movie/abc", guids=[], _data=_row(False), _autoReload=True)
    client = make_client([FakeSection(1, "Movies", "movie", items=[ready, loading])])

    found = {m.item_id: m.loading for m in client.find_by_provider_ids({"tmdb": "949"}, "movie")}

    assert found == {"302": False, "301": True}
    assert loading._autoReload is False


def test_item_is_loading_asks_the_library_listing_not_the_item():
    loading = make_movie(ratingKey=301, guids=[], _data=_row(False))
    ready = make_movie(ratingKey=302, _data=_row(True))
    client = make_client([FakeSection(1, "Movies", "movie", items=[loading, ready])])

    assert client.item_is_loading("301") is True
    assert client.item_is_loading("302") is False
    assert client.item_is_loading("999") is False
    assert client.server.fetches == [f"/library/all?id={key}&includeGuids=1" for key in ("301", "302", "999")]
    assert client.server.calls == []


def test_the_probe_item_is_never_one_plex_is_still_loading():
    loading = make_movie(ratingKey=301, title="A New One", guids=[], _data=_row(False))
    ready = make_movie(ratingKey=302, _data=_row(True))
    section = FakeSection(1, "Movies", "movie", items=[loading, ready])
    client = make_client([section])

    assert client._section_probe_item(section) is ready

    only_loading = FakeSection(2, "New Library", "movie", items=[make_movie(ratingKey=401, guids=[], _data=_row(False))])
    assert client._section_probe_item(only_loading) is None
    only_loading.items[0]._data.set("updatedAt", "1794461217")
    assert client._section_probe_item(only_loading) is only_loading.items[0]  # asked again, not remembered as empty


def test_find_by_provider_ids_handles_empty_section():
    client = make_client([FakeSection(1, "Movies", "movie", items=[])])
    assert client.find_by_provider_ids({"tmdb": "949"}, "movie") == []


def test_find_by_title_returns_unconfirmed_matches():
    # Legacy Plex agents expose no guids; title search must NOT require id confirmation
    legacy = make_movie(guids=[])
    other_year = make_movie(ratingKey=103, guids=[], year=2013)
    section = FakeSection(1, "Movies", "movie", items=[legacy, other_year])
    client = make_client([section, FakeSection(2, "TV", "show")])
    matches = client.find_by_title("Heat", "movie")
    assert sorted(m.item_id for m in matches) == ["101", "103"]
    assert client.find_by_title("Heat", "movie", library_keys=["2"]) == []


def test_find_by_provider_ids_respects_library_selection():
    movie = make_movie()
    section_a = FakeSection(1, "Movies", "movie", items=[movie])
    section_b = FakeSection(2, "Movies 4K", "movie", items=[make_movie(ratingKey=201)])
    client = make_client([section_a, section_b])
    matches = client.find_by_provider_ids({"tmdb": "949"}, "movie", library_keys=["2"])
    assert [m.item_id for m in matches] == ["201"]


def test_get_collections_smart_flag():
    coll = FakeItem(ratingKey=300, type="collection", title="James Bond", smart=True)
    section = FakeSection(1, "Movies", "movie", collections=[coll])
    client = make_client([section, FakeSection(3, "Music", "artist")])
    collections = client.get_collections()
    assert [c.title for c in collections] == ["James Bond"]
    assert collections[0].smart is True
    assert collections[0].library_name == "Movies"


def test_get_collections_asks_for_locks_and_labels_in_batches():
    """A listing row carries neither the poster lock nor the labels: both come a batch at a
    time, never one request per collection."""
    rows = [FakeItem(ratingKey=300 + n, type="collection", title=f"Set {n}") for n in range(5)]
    rows[1].full_locked, rows[1].full_labels = ["thumb"], ["Overlay", "Pinned"]
    rows[4].full_locked = ["art"]
    client = make_client([FakeSection(1, "Movies", "movie", collections=rows)])
    client.METADATA_BATCH = 2
    listed = client.get_collections("1")
    assert [key.split("?")[0] for key, _method, _data in client.server.calls] == [
        "/library/metadata/300,301", "/library/metadata/302,303", "/library/metadata/304"]
    assert [c.thumb_locked for c in listed] == [False, True, False, False, False]
    assert [c.tags for c in listed] == [[], ["Overlay", "Pinned"], [], [], []]
    assert all(c.native is None for c in listed)


def test_get_collections_keeps_the_listing_when_the_details_cannot_be_read():
    client = make_client([FakeSection(1, "Movies", "movie", collections=[FakeItem(ratingKey=300, type="collection", title="Bond")])])

    def down(*args, **kwargs):
        raise ConnectionError("down")

    client.server.query = down
    listed = client.get_collections("1")
    assert [(c.title, c.thumb_locked, c.tags) for c in listed] == [("Bond", None, [])]


def test_get_collection_items_lists_the_members_in_one_request():
    """Members come as listing rows from the collection's id: the collection itself is not
    fetched and no member costs a request of its own."""
    members = [make_movie(ratingKey=101, title="Dr. No"), make_movie(ratingKey=102, title="Goldfinger")]
    bond = FakeItem(ratingKey=300, type="collection", title="Bond", members=members)
    client = make_client([FakeSection(1, "Movies", "movie", collections=[bond])])
    listed = client.get_collections("1")
    client.server.calls.clear()
    client.server.fetchItem = lambda *a, **kw: (_ for _ in ()).throw(AssertionError("the collection is not fetched"))
    found = client.get_collection_items(listed[0])
    assert [(m.title, m.library_name, m.native) for m in found] == [("Dr. No", "Movies", None), ("Goldfinger", "Movies", None)]
    assert found[0].provider_ids == client._parse_item(members[0]).provider_ids != {}
    assert client.server.fetches == ["/library/collections/300/children?includeGuids=1"] and client.server.calls == []
    assert all(m._autoReload is False for m in members)

    # No answer is not an empty collection.
    def down(*args, **kwargs):
        raise ConnectionError("down")

    client.server.fetchItems = down
    try:
        client.get_collection_items(listed[0])
        raise AssertionError("a failed listing must raise")
    except ConnectionError:
        pass
    assert client.get_collection_items(MediaServerItem(item_id="", item_type="collection", title="X")) == []


def test_find_by_field_reads_listing_rows():
    """A label or genre search takes the rows as listed, items first and then the collections
    carrying it: a full parse would cost one request per match."""
    elf = make_movie(ratingKey=101, title="Elf", labels=[FakeLabel("Christmas")])
    heat = make_movie(ratingKey=102, title="Heat", labels=[])
    xmas = FakeItem(ratingKey=300, type="collection", title="Christmas Movies", labels=[FakeLabel("Christmas")])
    section = FakeSection(1, "Movies", "movie", items=[elf, heat], collections=[xmas])
    client = make_client([section])
    found = client.find_by_field("label", "Christmas", "1")
    assert [(i.title, i.item_type, i.native) for i in found] == [("Elf", "movie", None), ("Christmas Movies", "collection", None)]
    assert found[0].provider_ids == client._parse_item(elf).provider_ids != {}
    assert elf._autoReload is False and xmas._autoReload is False
    assert [(c["libtype"], c["label"], c["maxresults"]) for c in section.search_calls] == [(None, "Christmas", 500), ("collection", "Christmas", 500)]
    assert client.server.calls == [] and client.server.fetches == []
    assert [i.title for i in client.find_by_field("label", "Christmas", "1", include_collections=False)] == ["Elf"]
    assert client.find_by_field("bogus", "x", "1") == [] and client.find_by_field("label", "Christmas", "nope") == []
    # A studio is asked for by its exact name: asked plainly, Plex matches the letters anywhere in a name.
    section.search_calls.clear()
    client.find_by_field("studio", "HBO", "1", include_collections=False)
    assert section.search_calls == [{"libtype": None, "label": None, "container_start": 0, "maxresults": 500, "studio__exact": "HBO"}]
    # A network is a show's: a show library is asked for it by name, a movie library is not asked at all.
    section.search_calls.clear()
    assert client.find_by_field("network", "HBO", "1", include_collections=False) == [] and section.search_calls == []
    shows = FakeSection(2, "TV", "show", items=[FakeItem(ratingKey=201, type="show", title="Succession", labels=[])])
    shows.choices["network"] = ["HBO", "Channel 4"]
    client = make_client([shows])
    assert [i.title for i in client.find_by_field("network", "hbo", "2")] == ["Succession"]
    assert shows.search_calls == [{"libtype": None, "label": None, "container_start": 0, "maxresults": 500, "network": "HBO"}]  # no collections: none is on a network
    # A name the library has not is not asked for: given a bare number, Plex would take it for a tag's id.
    shows.search_calls.clear()
    assert client.find_by_field("network", "5", "2") == [] and client.find_by_field("label", "2024", "2") == [] and shows.search_calls == []


def test_field_values_lists_a_librarys_networks_and_nothing_where_plex_has_no_such_filter():
    from plexapi.exceptions import NotFound

    shows = FakeSection(2, "TV", "show")
    asked = []
    shows.listFilterChoices = lambda name: asked.append(name) or [SimpleNamespace(key="1", title="HBO"), SimpleNamespace(key="2", title="Netflix"), SimpleNamespace(key="3", title="")]
    movies = FakeSection(1, "Movies", "movie")

    def no_filter(name):
        raise NotFound(f'Unknown filter field "{name}" for libtype "movie".')

    movies.listFilterChoices = no_filter
    client = make_client([movies, shows])
    assert client.field_values("network", "2") == ["HBO", "Netflix"] and asked == ["network"]
    assert client.field_values("network", "1") == [] and client.field_values("network", "99") == []


def test_upload_image_posts_to_the_rating_key(tmp_path):
    client = make_client([])
    poster = tmp_path / "p.png"
    poster.write_bytes(b"poster-bytes")
    square = tmp_path / "s.png"
    square.write_bytes(b"square-bytes")
    # No plexapi object needed: the card's id is enough
    item = MediaServerItem(item_id="101", item_type="movie", title="Heat")
    assert client.upload_image(item, IMAGE_KIND_POSTER, str(poster))
    assert client.upload_image(item, IMAGE_KIND_SQUAREART, str(square))
    assert client.server.calls == [
        ("/library/metadata/101/posters", "post", b"poster-bytes"),
        ("/library/metadata/101/squareArts", "post", b"square-bytes"),
    ]
    assert not client.upload_image(item, "bogus", str(poster))
    assert not client.upload_image(MediaServerItem(item_id="", item_type="movie", title="?"), IMAGE_KIND_POSTER, str(poster))


def _listed(item_id, library, item_type="movie"):
    return MediaServerItem(item_id=str(item_id), item_type=item_type, title=f"Item {item_id}", library_key=f"machine1:/library/sections/{library}")


def test_unlock_images_takes_one_edit_per_library_and_item_type():
    """Plex unlocks the image fields of many items in one library edit. The items are grouped
    by library and item type, every wanted kind goes in the same request, and the ids of the
    items that could not be unlocked come back."""
    client = make_client([FakeSection(1, "Movies", "movie"), FakeSection(2, "TV", "show")])
    items = [_listed(101, 1), _listed(102, 1), _listed(201, 2, "show"), _listed(211, 2, "season"), _listed(301, 9), _listed(401, 1, "track"),
             MediaServerItem(item_id="501", item_type="movie", title="No library")]
    failed = client.unlock_images(items, [IMAGE_KIND_POSTER, IMAGE_KIND_LOGO])
    assert failed == {"301", "401", "501"}  # an unknown library, an item type with no edit, no library at all
    assert client.server.calls == [
        ("/library/sections/1/all?type=1&id=101%2C102&thumb.locked=0&clearLogo.locked=0", "put", None),
        ("/library/sections/2/all?type=2&id=201&thumb.locked=0&clearLogo.locked=0", "put", None),
        ("/library/sections/2/all?type=3&id=211&thumb.locked=0&clearLogo.locked=0", "put", None),
    ]

    # A long list goes in several requests; one Plex refuses fails just its own ids.
    client = make_client([FakeSection(1, "Movies", "movie")])
    client.EDIT_BATCH = 2
    answer = client.server.query

    def refuse_second(key, method=None, **kwargs):
        if "id=3%2C4" in key:
            raise RuntimeError("bad request")
        return answer(key, method=method, **kwargs)

    client.server.query = refuse_second
    assert client.unlock_images([_listed(n, 1) for n in range(1, 6)], [IMAGE_KIND_SQUAREART]) == {"3", "4"}
    assert [key for key, _method, _data in client.server.calls] == [
        "/library/sections/1/all?type=1&id=1%2C2&squareArt.locked=0", "/library/sections/1/all?type=1&id=5&squareArt.locked=0"]


def test_reset_images_selects_plexs_own_image_without_fetching_the_item():
    """Each kind costs a list of the item's images and one select of the first provider image.
    A kind with uploads only has its selection deleted, and one refresh follows for all of
    those. The item itself is never fetched, and one kind failing leaves the others alone."""
    class Image:
        def __init__(self, key, picked):
            self.ratingKey, self._picked = key, picked

        def select(self):
            self._picked.append(self.ratingKey)

    picked, listed = [], []
    lists = {
        "/library/metadata/101/posters": lambda: [Image("upload://posters/abc", picked), Image("metadata://posters/tmdb", picked), Image("metadata://posters/other", picked)],
        "/library/metadata/101/arts": lambda: [Image("upload://art/def", picked)],
        "/library/metadata/101/clearLogos": lambda: (_ for _ in ()).throw(RuntimeError("timeout")),
        "/library/metadata/101/squareArts": lambda: [],
    }

    def fetch(key, cls=None, **kwargs):
        listed.append(key)
        return lists[key]()

    client = make_client([FakeSection(1, "Movies", "movie")])
    client.server.fetchItems = fetch
    client.server.fetchItem = lambda *a, **kw: (_ for _ in ()).throw(AssertionError("the item is not fetched"))
    kinds = [IMAGE_KIND_POSTER, IMAGE_KIND_BACKGROUND, IMAGE_KIND_LOGO, IMAGE_KIND_SQUAREART]
    done = client.reset_images(_listed(101, 1), kinds, unlocked=True)
    assert done == {IMAGE_KIND_POSTER: True, IMAGE_KIND_BACKGROUND: True, IMAGE_KIND_LOGO: False, IMAGE_KIND_SQUAREART: True}
    assert picked == ["metadata://posters/tmdb"] and listed == list(lists)
    assert client.server.calls == [  # no unlock: the batch did that
        ("/library/metadata/101/art", "delete", None), ("/library/metadata/101/squareArt", "delete", None), ("/library/metadata/101/refresh", "put", None)]

    # On its own the reset unlocks first, and an item that stays locked is left as it is.
    client = make_client([FakeSection(1, "Movies", "movie")])
    client.server.fetchItems = lambda key, cls=None, **kw: [Image("metadata://posters/tmdb", picked)]
    assert client.reset_image(_listed(102, 1), IMAGE_KIND_POSTER) is True
    assert client.server.calls == [("/library/sections/1/all?type=1&id=102&thumb.locked=0", "put", None)] and picked[-1] == "metadata://posters/tmdb"
    assert client.reset_image(_listed(103, 9), IMAGE_KIND_POSTER) is False and len(client.server.calls) == 1

    # A collection refreshes through its own address, as Plex wants it.
    client = make_client([FakeSection(1, "Movies", "movie")])
    client.server.fetchItems = lambda key, cls=None, **kw: []
    assert client.reset_images(_listed(900, 1, "collection"), [IMAGE_KIND_POSTER], unlocked=True) == {IMAGE_KIND_POSTER: True}
    assert client.server.calls == [("/library/metadata/900/thumb", "delete", None), ("/library/collections/900/refresh", "put", None)]


def test_reset_images_leaves_an_item_already_on_plexs_own_image_as_it_is():
    """Plex's image list says which image is shown: one of Plex's own is kept, never swapped for
    the first one in the list. Only a shown upload is replaced."""
    class Image:
        def __init__(self, key, selected=False):
            self.ratingKey, self.selected = key, selected

        def select(self):
            picked.append(self.ratingKey)

    picked: list = []
    lists = {
        "/library/metadata/101/posters": [Image("https://m.media-amazon.com/x.jpg"), Image("metadata://posters/agent_b", selected=True)],
        "/library/metadata/101/arts": [Image("metadata://art/agent"), Image("upload://art/ours", selected=True)],
        "/library/metadata/101/clearLogos": [Image("metadata://clearLogos/agent"), Image("upload://clearLogos/ours")],  # nothing selected
    }
    client = make_client([FakeSection(1, "Movies", "movie")])
    client.server.fetchItems = lambda key, cls=None, **kw: lists[key]
    already: set = set()
    done = client.reset_images(_listed(101, 1), [IMAGE_KIND_POSTER, IMAGE_KIND_BACKGROUND, IMAGE_KIND_LOGO], unlocked=True, already=already)
    assert done == {IMAGE_KIND_POSTER: True, IMAGE_KIND_BACKGROUND: True, IMAGE_KIND_LOGO: True}
    assert already == {IMAGE_KIND_POSTER}                                   # left as it was: no select, not the web image first in line
    assert picked == ["metadata://art/agent", "metadata://clearLogos/agent"] and client.server.calls == []
    # Nobody listening: the same choices.
    picked.clear()
    assert client.reset_images(_listed(101, 1), [IMAGE_KIND_POSTER], unlocked=True) == {IMAGE_KIND_POSTER: True} and picked == []


def test_selected_image_key_tells_a_blank_poster_from_no_answer():
    """Plex listing the item's posters with none selected shows no poster at all: that is an
    answer, unlike a lookup that fails."""
    class Image:
        def __init__(self, key, selected=False):
            self.ratingKey, self.selected = key, selected

    client = make_client([])
    item = MediaServerItem(item_id="101", item_type="movie", title="Heat")
    images = [Image("metadata://posters/agent"), Image("upload://posters/abc", selected=True)]
    client.server.fetchItems = lambda key, cls=None, **kw: images
    assert client.selected_image_key(item, IMAGE_KIND_POSTER) == "upload://posters/abc"
    images[1].selected = False
    assert client.selected_image_key(item, IMAGE_KIND_POSTER) == NO_IMAGE_SELECTED
    client.server.fetchItems = lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("down"))
    assert client.selected_image_key(item, IMAGE_KIND_POSTER) == ""


def test_shared_copies_asks_each_title_then_lists_every_library_once():
    """A title in two libraries (Movies and 4K Movies) is two items with ONE bundle folder. A run
    touching a few titles asks Plex about each, one request per title; past SHARED_LOOKUPS titles
    every library is listed once instead. An edition has a bundle of its own, a season answers
    for its show, and a collection is never asked about."""
    from urllib.parse import unquote

    def where(key, title):
        return {"librarySectionID": key, "librarySectionKey": f"/library/sections/{key}", "librarySectionTitle": title}

    hd = make_movie(ratingKey=101, guid="plex://movie/heat", editionTitle=None)
    uhd = make_movie(ratingKey=201, guid="plex://movie/heat", editionTitle=None, **where(2, "4K Movies"))
    cut = make_movie(ratingKey=202, guid="plex://movie/heat", **where(2, "4K Movies"))  # Director's Cut
    solo = make_movie(ratingKey=102, title="Thief", guid="plex://movie/thief", editionTitle=None)
    show = FakeItem(ratingKey=301, type="show", title="Done", guid="plex://show/done", guids=[], **where(3, "TV Shows"))
    show_4k = FakeItem(ratingKey=401, type="show", title="Done", guid="plex://show/done", guids=[], **where(4, "4K TV"))
    sections = [FakeSection(1, "Movies", "movie", [hd, solo]), FakeSection(2, "4K Movies", "movie", [uhd, cut]),
                FakeSection(3, "TV Shows", "show", [show]), FakeSection(4, "4K TV", "show", [show_4k])]
    client = make_client(sections)
    asked = []

    def by_guid(key, cls=None, **kwargs):
        assert key.startswith("/library/all?guid=")
        guid = unquote(key.split("=", 1)[1])
        asked.append(guid)
        return [i for s in sections for i in s.items if i.guid == guid]

    client.server.fetchItems = by_guid
    parsed = {raw.ratingKey: client._parse_item(raw, bulk=True) for raw in (hd, uhd, cut, solo, show, show_4k)}
    copies = client.shared_copies(parsed[101])
    assert sorted(c.item_id for c in copies) == ["101", "201"] and asked == ["plex://movie/heat"]
    assert client.shared_copies(parsed[201]) == copies and len(asked) == 1  # one request per title
    assert client.shared_copies(parsed[202]) == [] and client.shared_copies(parsed[102]) == []
    season = MediaServerItem(item_id="311", item_type="season", title="Season 1", index=1)
    assert sorted(c.item_id for c in client.shared_copies(season, parsed[301])) == ["301", "401"]
    collection = MediaServerItem(item_id="9", item_type="collection", title="Heat Collection", guid="collection://heat")
    assert client.shared_copies(collection) == []
    assert asked == ["plex://movie/heat", "plex://movie/heat", "plex://movie/thief", "plex://show/done"]

    # A big run: once enough titles were asked about, every library is listed once.
    client.SHARED_LOOKUPS = 4
    pages = sum(len(s.search_calls) for s in sections)
    ronin = MediaServerItem(item_id="103", item_type="movie", title="Ronin", guid="plex://movie/ronin")
    assert client.shared_copies(ronin) == [] and len(asked) == 4
    assert sum(len(s.search_calls) for s in sections) == pages + 4  # one page per library
    assert sorted(c.item_id for c in client.shared_copies(parsed[201])) == ["101", "201"]
    assert sorted(c.item_id for c in client.shared_copies(season, parsed[401])) == ["301", "401"]
    assert sum(len(s.search_calls) for s in sections) == pages + 4 and len(asked) == 4

    # Plex not answering: None, so callers leave a bundle that may be shared alone.
    down = make_client(sections)
    down.server.fetchItems = lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("down"))
    assert down.shared_copies(parsed[101]) is None
    down.SHARED_LOOKUPS = 1
    for section in sections:
        section.search = lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("down"))
    assert down.shared_copies(parsed[102]) is None and down.shared_copies(parsed[101]) is None


def test_remove_label_only_when_present():
    section = FakeSection(1, "Movies", "movie", items=[make_movie(), make_movie(ratingKey=102, title="Thief", labels=[])])
    client = make_client([section])
    heat, thief = client.get_library_items("1")
    assert client.remove_label(heat, "Overlay")
    assert client.server.calls[-1] == (
        "/library/sections/1/all?id=101&label.locked=1&label[].tag.tag-=Overlay&type=1",
        "put",
        None,
    )
    assert not client.remove_label(heat, "Overlay")  # gone now
    assert not client.remove_label(heat, "Missing")
    assert not client.remove_label(thief, "Overlay")
    assert len([c for c in client.server.calls if c[1] == "put"]) == 1


def test_labeled_item_ids_covers_shows_seasons_and_collections():
    season = FakeItem(ratingKey=401, type="season", title="Season 1", index=1, labels=[FakeLabel("Overlay")])
    show = FakeItem(ratingKey=400, type="show", title="The Wire", labels=[FakeLabel("Overlay")], seasons_list=[season])
    plain = FakeItem(ratingKey=500, type="show", title="Plain", labels=[], seasons_list=[])
    collection = FakeItem(ratingKey=900, type="collection", title="HBO", labels=[FakeLabel("Overlay")])
    section = FakeSection(2, "TV", "show", items=[show, plain], collections=[collection])
    client = make_client([section])
    assert client.labeled_item_ids("2", "Overlay") == {"400", "401", "900"}
    assert [c["libtype"] for c in section.search_calls] == ["show", "season", "collection"]
    assert client.labeled_item_ids("machine1:2", "Overlay") == {"400", "401", "900"}
    assert client.labeled_item_ids("2", "Other") == set()


def test_get_library_items_pages_and_keeps_only_the_card():
    rows = [make_movie(ratingKey=100 + n, title=f"Movie {n}") for n in range(5)]
    section = FakeSection(1, "Movies", "movie", items=rows)
    client = make_client([section])
    client.LISTING_PAGE = 2
    items = client.get_library_items("1")
    assert [i.item_id for i in items] == ["100", "101", "102", "103", "104"]
    assert [(c["container_start"], c["maxresults"]) for c in section.search_calls] == [(0, 2), (2, 2), (4, 2)]
    assert all(i.native is None for i in items)
    assert all(row._autoReload is False for row in rows)
    assert items[0].paths == ["/movies/Heat (1995)/Heat.mkv"]


def test_get_libraries_and_seasons():
    show_native = FakeItem(
        ratingKey=400,
        type="show",
        title="The Wire",
        guids=[FakeGuid("tvdb://79126")],
        librarySectionID=2,
        full_locations=["/tv/The Wire (2002)"],
        seasons_list=[
            FakeItem(ratingKey=401, type="season", title="Season 1", index=1, parentTitle="The Wire"),
        ],
    )
    section = FakeSection(2, "TV", "show", items=[show_native])
    client = make_client([section])
    assert [(l.key, l.type) for l in client.get_libraries()] == [("2", "show")]
    show = client.get_library_items("2")[0]
    assert show.native is None
    assert show.paths == ["/tv/The Wire (2002)"]
    seasons = client.get_seasons(show)
    # Listing rows only carry the section id; the key keeps the full-object form upload records use
    assert show.library_key == "machine1:/library/sections/2"
    assert [(s.item_id, s.index, s.parent_title, s.library_key) for s in seasons] == [("401", 1, "The Wire", "machine1:/library/sections/2")]
    assert client.get_seasons(MediaServerItem(item_id="", item_type="show", title="?")) == []


def test_get_library_items_fills_show_paths_in_one_batch():
    shows = [FakeItem(ratingKey=400 + n, type="show", title=f"Show {n}", full_locations=[f"/tv/Show {n} (2000)"]) for n in range(3)]
    shows.append(FakeItem(ratingKey=499, type="show", title="No files", full_locations=[]))
    section = FakeSection(2, "TV", "show", items=shows)
    client = make_client([section])
    items = client.get_library_items("2")
    # Listings carry no Location for shows; one multi-key metadata request fills them
    assert [c[0] for c in client.server.calls] == ["/library/metadata/400,401,402,499"]
    assert [i.paths for i in items] == [["/tv/Show 0 (2000)"], ["/tv/Show 1 (2000)"], ["/tv/Show 2 (2000)"], []]


class FakePoster:
    def __init__(self, rating_key, thumb, selected=False):
        self.ratingKey = rating_key
        self.thumb = thumb
        self.selected = selected
        self.selects = 0

    def select(self):
        self.selects += 1


def _poster_client(posters):
    client = make_client([])
    served = []

    class Got:
        def __init__(self, url):
            self.content = f"image at {url}".encode()
            self.gone = "gone" in url  # an image Plex no longer has

        def raise_for_status(self):
            if self.gone:
                raise RuntimeError("404")

    client.server.fetchItems = lambda key, cls=None, **kw: list(posters) if key.endswith("/posters") else []
    client.server.url = lambda path, includeToken=False: f"http://plex.local{path}{'&token' if includeToken else ''}"
    client.server._session.get = lambda url, timeout=None: (served.append(url), Got(url))[1]
    return client, served


def test_server_poster_is_a_provider_poster_never_an_upload():
    item = MediaServerItem(item_id="7", item_type="movie", title="Heat")
    ours = FakePoster("upload://posters/abc", "/library/metadata/7/file?url=upload", selected=True)
    first = FakePoster("metadata://posters/tmdb1", "/library/metadata/7/file?url=first")
    picked = FakePoster("https://image.example/p2.jpg", "/library/metadata/7/file?url=second")
    client, served = _poster_client([ours, first, picked])

    # Our upload is selected (state lost, or a hand upload): the first provider poster is the source, never the upload.
    ref, raw = client.server_poster(item)
    assert ref == "metadata://posters/tmdb1" and raw == b"image at http://plex.local/library/metadata/7/file?url=first&token"
    # A recorded reference wins while Plex still has it; a vanished one falls back.
    assert client.server_poster(item, "https://image.example/p2.jpg")[0] == "https://image.example/p2.jpg"
    assert client.server_poster(item, "metadata://posters/gone")[0] == "metadata://posters/tmdb1"
    # Before any upload, the provider poster Plex has selected is the one kept.
    ours.selected, picked.selected = False, True
    assert client.server_poster(item)[0] == "https://image.example/p2.jpg"
    # Nothing but uploads: Plex has no poster of its own to give.
    client, _ = _poster_client([ours])
    assert client.server_poster(item) is None


def test_a_recorded_bundle_image_is_fetched_by_name_without_the_listing():
    item = MediaServerItem(item_id="7", item_type="episode", title="Pilot")
    ours = FakePoster("upload://posters/abc", "/library/metadata/7/file?url=upload", selected=True)
    first = FakePoster("metadata://posters/tmdb1", "/library/metadata/7/file?url=first")
    client, served = _poster_client([ours, first])
    listings = []
    listed = client.server.fetchItems
    client.server.fetchItems = lambda key, cls=None, **kw: (listings.append(key), listed(key, cls=cls, **kw))[1]

    ref, raw = client.server_poster(item, "metadata://posters/tv.plex.agents.series_abc")
    assert ref == "metadata://posters/tv.plex.agents.series_abc" and listings == []
    assert served == ["http://plex.local/library/metadata/7/file?url=metadata%3A%2F%2Fposters%2Ftv.plex.agents.series_abc&token"]
    assert raw == f"image at {served[0]}".encode()
    # Plex no longer serves it: the listing answers, as it does for a provider's own address and for no reference.
    assert client.server_poster(item, "metadata://posters/gone")[0] == "metadata://posters/tmdb1" and len(listings) == 1
    assert client.server_poster(item, "https://image.example/p2.jpg")[0] == "metadata://posters/tmdb1" and len(listings) == 2
    assert client.server_poster(item)[0] == "metadata://posters/tmdb1" and len(listings) == 3


def test_a_frame_from_the_video_is_plexs_own_image_only_when_asked_for():
    item = MediaServerItem(item_id="7", item_type="episode", title="Pilot")
    name = "media://5/abc.bundle/Contents/Thumbnails/thumb1.jpg"
    frame = FakePoster(name, "/library/metadata/7/file?url=frame", selected=True)
    # An episode no provider has a still of: the frame is all Plex lists, so there is nothing to badge.
    client, served = _poster_client([frame])
    assert client.server_poster(item) is None and client.server_poster(item, name) is None and served == []
    assert client.is_video_frame(name) and not client.is_video_frame("metadata://posters/tmdb1") and not client.is_video_frame("")
    # Asked for, the frame is the source, and it still is with a badge of ours selected over it.
    assert client.server_poster(item, frame=True) == (name, b"image at http://plex.local/library/metadata/7/file?url=frame&token")
    ours = FakePoster("upload://posters/abc", "/library/metadata/7/file?url=upload", selected=True)
    client, _ = _poster_client([ours, frame])
    assert client.server_poster(item, name, frame=True)[0] == name and client.server_poster(item, name) is None
    # A still has arrived: it is the source, though the frame is the image Plex still shows.
    still = FakePoster("metadata://posters/tmdb1", "/library/metadata/7/file?url=still")
    client, _ = _poster_client([still, frame])
    assert client.server_poster(item)[0] == "metadata://posters/tmdb1" and client.server_poster(item, name)[0] == "metadata://posters/tmdb1"
    assert client.server_poster(item, name, frame=True)[0] == "metadata://posters/tmdb1"
    # Giving the frame back is still a matter of selecting it.
    native = FakeItem(unlockPoster=lambda: None)
    assert client.restore_server_poster(MediaServerItem(item_id="7", item_type="episode", title="Pilot", native=native), name) is True and frame.selects == 1


def test_restore_server_poster_selects_the_recorded_one_or_resets():
    unlocked = []
    native = FakeItem(unlockPoster=lambda: unlocked.append("unlock"))
    item = MediaServerItem(item_id="7", item_type="movie", title="Heat", native=native)
    ours = FakePoster("upload://posters/abc", "/x", selected=True)
    first = FakePoster("metadata://posters/tmdb1", "/a")
    picked = FakePoster("https://image.example/p2.jpg", "/b")
    client, _ = _poster_client([ours, first, picked])
    resets = []
    client.reset_poster = lambda it: (resets.append(it.item_id), True)[1]

    assert client.restore_server_poster(item, "https://image.example/p2.jpg") is True
    assert picked.selects == 1 and first.selects == 0 and unlocked == ["unlock"] and resets == []
    # The recorded poster is gone, or none was recorded: the ordinary reset picks Plex's first provider poster.
    assert client.restore_server_poster(item, "metadata://posters/gone") is True and resets == ["7"]
    assert client.restore_server_poster(item) is True and resets == ["7", "7"]
    assert client.restore_server_poster(item, "upload://posters/abc") is True and ours.selects == 0  # an upload is never restored


def _video(rating_key, resolution, file, *, dovi=False, transfer=None, audio=(), parent=None, grandparent=None):
    row = Element("Video", ratingKey=str(rating_key))
    if parent:
        row.set("parentRatingKey", str(parent))
    if grandparent:
        row.set("grandparentRatingKey", str(grandparent))
    part = SubElement(SubElement(row, "Media", videoResolution=resolution), "Part", file=file)
    video = SubElement(part, "Stream", streamType="1")
    if dovi:
        video.set("DOVIPresent", "1")
    if transfer:
        video.set("colorTrc", transfer)
    for title in audio:
        SubElement(part, "Stream", streamType="2", extendedDisplayTitle=title)
    return row


def test_a_library_says_which_language_its_metadata_is_in():
    tv, anime = FakeSection(2, "TV", "show"), FakeSection(3, "Anime", "show")
    tv.language = "en-US"
    client = make_client([tv, anime])
    assert [(l.key, l.language) for l in client.get_libraries()] == [("2", "en-US"), ("3", "")]
    assert client.library_language("2") == "en-US" and client.library_language(client.global_library_key("2")) == "en-US"
    assert client.library_language("3") == "" and client.library_language("9") == ""


def test_media_files_read_codecs_channels_runtime_and_languages():
    video = Element("Video", ratingKey="1")
    media = SubElement(video, "Media", videoResolution="1080", videoCodec="H264", audioCodec="eac3", audioChannels="2", aspectRatio="2.35", duration="6461789",
                       bitrate="12702", width="1920", height="816")
    part = SubElement(media, "Part", file="/m/Film.mkv")
    SubElement(part, "Stream", streamType="1", codec="h264", languageTag="en", languageCode="eng")
    SubElement(part, "Stream", streamType="2", codec="eac3", channels="6", language="English", languageTag="en-US", languageCode="eng", displayTitle="English (EAC3 5.1)")
    SubElement(part, "Stream", streamType="2", codec="aac", channels="2", language="Deutsch", languageCode="ger", displayTitle="Deutsch (AAC Stereo)")
    SubElement(part, "Stream", streamType="2", codec="aac", channels="2", displayTitle="Unknown (AAC Stereo)")
    SubElement(part, "Stream", streamType="3", codec="srt", languageTag="en", languageCode="eng")
    SubElement(part, "Stream", streamType="3", codec="pgs", languageTag="en", languageCode="eng")
    SubElement(part, "Stream", streamType="3", codec="srt", languageTag="pt-BR", languageCode="por")
    entry = PlexClient._media_files(video)[0]
    assert (entry["video_codec"], entry["channels"], entry["aspect"], entry["width"], entry["height"]) == ("h264", 6.0, 2.35, 1920.0, 816.0)  # the most channels a track has
    assert round(entry["minutes"], 1) == 107.7 and round(entry["bitrate"], 1) == 12.7  # Mbps
    assert entry["audio_languages"] == ["en", "ger"]  # two letters where Plex has them, each once; a track of no language is none
    assert entry["subtitle_languages"] == ["en", "pt"]
    bare = Element("Video", ratingKey="2")
    SubElement(SubElement(bare, "Media", videoResolution="sd"), "Part", file="/m/Old.avi")
    old = PlexClient._media_files(bare)[0]
    assert (old["video_codec"], old["channels"], old["aspect"], old["minutes"], old["audio_languages"]) == ("", 0.0, 0.0, 0.0, [])


def test_library_media_reports_each_full_page_while_more_are_to_come(monkeypatch):
    client = make_client([FakeSection("2", "TV", "show")])
    monkeypatch.setattr(type(client), "LISTING_PAGE", 2)
    rows = [_video(300 + n, "720", f"/tv/S01E0{n}.mkv", parent=21, grandparent=20) for n in range(1, 6)]

    def query(path, **kwargs):
        start = int(path.split("X-Plex-Container-Start=")[1].split("&")[0])
        root = Element("MediaContainer")
        root.extend(rows[start:start + 2])
        return root

    client.server.query = query
    heard = []
    media = client.library_media("2", on_page=heard.append)
    assert heard == [2, 4] and len(media["20"]) == 5       # after each full page, never after the last one
    assert len(client.library_media("2")["20"]) == 5       # nobody listening: the same listing


def test_library_media_lists_every_file_with_its_streams_in_one_listing():
    movies = FakeSection("1", "Movies", "movie")
    shows = FakeSection("2", "TV", "show")
    client = make_client([movies, shows])
    asked = []
    rows = {
        "1": [_video(101, "4k", "/m/Film [DV HDR10].mkv", dovi=True, transfer="smpte2084", audio=["English (TrueHD 7.1)", "Commentary (AAC Stereo)"]),
              _video(102, "1080", "/m/Other.mkv", transfer="arib-std-b67"), _video(103, "sd", "/m/Old.avi")],
        "2": [_video(301, "720", "/tv/S01E01.mkv", parent=21, grandparent=20), _video(302, "720", "/tv/S01E02.mkv", parent=21, grandparent=20),
              _video(303, "4k", "/tv/S02E01.mkv", parent=22, grandparent=20)],
    }

    def query(path, **kwargs):
        asked.append(path)
        section = path.split("/library/sections/")[1].split("/")[0]
        root = Element("MediaContainer")
        if "X-Plex-Container-Start=0&" in path:
            root.extend(rows[section])
        return root

    client.server.query = query
    media = client.library_media("machine1:/library/sections/1")
    assert asked == ["/library/sections/1/all?type=1&includeElements=Stream&X-Plex-Container-Start=0&X-Plex-Container-Size=500"]  # one request, streams included
    known = ("resolution", "hdr", "dovi", "path", "audio_titles")
    assert len(media["101"]) == 1 and {key: media["101"][0][key] for key in known} == {
        "resolution": "4k", "hdr": True, "dovi": True, "path": "/m/Film [DV HDR10].mkv", "audio_titles": ["English (TrueHD 7.1)", "Commentary (AAC Stereo)"]}
    assert (media["102"][0]["hdr"], media["102"][0]["dovi"]) == (True, False)   # HLG counts as HDR, as Plex's own HDR filter does
    assert (media["103"][0]["resolution"], media["103"][0]["hdr"], media["103"][0]["audio_titles"]) == ("sd", False, [])
    # Episodes are grouped under their show and under their season.
    tv = client.library_media("2")
    assert "type=4&includeElements=Stream" in asked[-1]
    assert [f["path"] for f in tv["20"]] == ["/tv/S01E01.mkv", "/tv/S01E02.mkv", "/tv/S02E01.mkv"]
    assert [f["path"] for f in tv["21"]] == ["/tv/S01E01.mkv", "/tv/S01E02.mkv"] and [f["resolution"] for f in tv["22"]] == ["4k"]
    assert client.library_media("nope") == {}

    # One item at a time (an upload): the movie itself, a season's children.
    asked.clear()
    client.server.query = lambda path, **kwargs: (asked.append(path), Element("MediaContainer"))[1]
    for item_type, expected in (("movie", "/library/metadata/7?X-Plex"), ("season", "/library/metadata/7/children?includeElements=Stream&X-Plex")):
        assert client.item_media(MediaServerItem(item_id="7", item_type=item_type, title="X")) == [] and asked[-1].startswith(expected)
    assert client.item_media(MediaServerItem(item_id="7", item_type="collection", title="X")) == []


def test_item_media_reads_a_shows_episodes_with_their_streams():
    """Plex leaves the streams out of a show's allLeaves, so a show read that way has no audio
    titles, HDR or languages. Its library's episode listing, narrowed to the show, has them."""
    client = make_client([FakeSection("2", "TV", "show")])
    asked = []
    episodes = [_video(301, "720", "/tv/S01E01.mkv", parent=21, grandparent=20, audio=["Japanese (AAC Stereo)"]),
                _video(303, "4k", "/tv/S02E01.mkv", parent=22, grandparent=20, dovi=True)]
    for stream in episodes[0].iter("Stream"):
        if stream.get("streamType") == "2":
            stream.set("languageTag", "ja")

    def query(path, **kwargs):
        asked.append(path)
        root = Element("MediaContainer")
        if "X-Plex-Container-Start=0&" not in path:
            return root
        if path.startswith("/library/sections/2/all?type=4&show.id=20&"):
            root.extend(episodes)
        elif path.startswith("/library/metadata/20/children?"):
            SubElement(root, "Directory", title="All episodes")  # the row Plex puts first: no season, no key
            SubElement(root, "Directory", type="season", ratingKey="21")
            SubElement(root, "Directory", type="season", ratingKey="22")
        elif path.startswith("/library/metadata/21/children?"):
            root.append(episodes[0])
        elif path.startswith("/library/metadata/22/children?"):
            root.append(episodes[1])
        return root

    client.server.query = query
    show = MediaServerItem(item_id="20", item_type="show", title="Show", library_key="machine1:/library/sections/2")
    files = client.item_media(show)
    assert asked == ["/library/sections/2/all?type=4&show.id=20&includeElements=Stream&X-Plex-Container-Start=0&X-Plex-Container-Size=500"]  # one request, never allLeaves
    assert [(f["path"], f["audio_languages"], f["audio_titles"], f["dovi"]) for f in files] == [
        ("/tv/S01E01.mkv", ["ja"], ["Japanese (AAC Stereo)"], False), ("/tv/S02E01.mkv", [], [], True)]
    # A show whose library is not known is read season by season: a season's children carry their streams.
    asked.clear()
    bare = client.item_media(MediaServerItem(item_id="20", item_type="show", title="Show"))
    assert bare == files
    assert [path.split("X-Plex")[0] for path in asked] == ["/library/metadata/20/children?", "/library/metadata/21/children?includeElements=Stream&",
                                                          "/library/metadata/22/children?includeElements=Stream&"]
    # A request that fails gives no files, as before.
    client.server.query = lambda path, **kwargs: (_ for _ in ()).throw(ConnectionError("down"))
    assert client.item_media(show) == [] and client.item_media(MediaServerItem(item_id="20", item_type="show", title="Show")) == []


# ── a library's listing is read once per job ──
def _two_listed_libraries():
    """A client that has listed its two libraries once: (client, movies, shows, the movie Heat as listed)."""
    movies = FakeSection(1, "Movies", "movie", items=[make_movie(), make_movie(ratingKey=102, title="Thief", labels=[])])
    wire = FakeItem(ratingKey=400, type="show", title="The Wire", full_locations=["/tv/The Wire (2002)"],
                    librarySectionID=2, librarySectionKey="/library/sections/2", librarySectionTitle="TV")
    shows = FakeSection(2, "TV", "show", items=[wire])
    client = make_client([movies, shows])
    heat = client.get_library_items("1")[0]
    client.get_library_items("2")
    return client, movies, shows, heat


def _listings(section):
    """How many times the library's movies or shows were asked for."""
    return len([call for call in section.search_calls if call["libtype"] == section.type and call["label"] is None])


def test_a_library_listed_again_is_not_asked_for_again():
    """The upload job lists a library for its index and the overlay engine lists it again on the
    same client: the second listing costs Plex nothing, show paths included."""
    client, movies, shows, heat = _two_listed_libraries()
    asked = list(client.server.calls)
    again = client.get_library_items("machine1:/library/sections/1")  # however the library is named
    assert [i.item_id for i in again] == ["101", "102"] and again[0] == heat and again[0] is not heat
    assert [i.paths for i in client.get_library_items("2")] == [["/tv/The Wire (2002)"]]
    assert (_listings(movies), _listings(shows)) == (1, 1) and client.server.calls == asked == [("/library/metadata/400", None, None)]
    # What one caller fills in on its items (the upload job's lock check) is not handed to the next.
    again[0].thumb_locked = True
    assert client.get_library_items("1")[0].thumb_locked is None and _listings(movies) == 1


class _OwnImage:
    def __init__(self, key, on_write):
        self.ratingKey, self.thumb, self.selected, self._on_write = key, "/x", False, on_write

    def select(self):
        self._on_write()


@pytest.mark.parametrize("change", ["an upload", "an upload that fails", "an unlock", "a provider image selected", "an upload deleted",
                                    "a delete that fails", "the recorded poster put back", "a label removed"])
def test_a_library_this_client_changed_is_read_again(change, tmp_path):
    """Every way the client changes an item ends its library's kept read, once the change is
    over: a listing that ended while the change was on its way may not hold it. The other
    library still lists from its read."""
    client, movies, shows, heat = _two_listed_libraries()
    answer = client.server.query

    def on_write():
        client.get_library_items("1")  # a listing that ends while the change is on its way

    def query(key, method=None, **kwargs):
        if method is not None:
            on_write()
            if change.endswith("that fails"):
                raise RuntimeError("down")
        return answer(key, method=method, **kwargs)

    client.server.query = query
    poster = tmp_path / "p.png"
    poster.write_bytes(b"poster")
    if change == "an upload":
        assert client.upload_image(heat, IMAGE_KIND_POSTER, str(poster))
    elif change == "an upload that fails":
        with pytest.raises(RuntimeError):
            client.upload_image(heat, IMAGE_KIND_POSTER, str(poster))
    elif change == "an unlock":
        assert client.unlock_images([heat], [IMAGE_KIND_POSTER]) == set()
    elif change == "a provider image selected":
        client.server.fetchItems = lambda key, cls=None, **kw: [_OwnImage("metadata://posters/tmdb", on_write)]
        assert client.reset_images(heat, [IMAGE_KIND_POSTER], unlocked=True) == {IMAGE_KIND_POSTER: True}
    elif change == "an upload deleted":  # the delete, then the refresh that follows it
        client.server.fetchItems = lambda key, cls=None, **kw: []
        assert client.reset_images(heat, [IMAGE_KIND_POSTER], unlocked=True) == {IMAGE_KIND_POSTER: True}
    elif change == "a delete that fails":
        client.server.fetchItems = lambda key, cls=None, **kw: []
        assert client.reset_images(heat, [IMAGE_KIND_POSTER], unlocked=True) == {IMAGE_KIND_POSTER: False}
    elif change == "the recorded poster put back":
        client.server.fetchItems = lambda key, cls=None, **kw: [_OwnImage("metadata://posters/tmdb1", on_write)]
        client.server.fetchItem = lambda key: FakeItem(unlockPoster=lambda: None)
        assert client.restore_server_poster(heat, "metadata://posters/tmdb1") is True
    else:
        assert client.remove_label(heat, "Overlay")
    read = _listings(movies)
    client.get_library_items("1")
    assert _listings(movies) == read + 1
    client.get_library_items("2")
    assert _listings(shows) == 1


def test_a_change_to_an_item_of_an_unknown_library_has_every_library_read_again(tmp_path):
    client, movies, shows, _heat = _two_listed_libraries()
    poster = tmp_path / "p.png"
    poster.write_bytes(b"poster")
    assert client.upload_image(MediaServerItem(item_id="101", item_type="movie", title="Heat"), IMAGE_KIND_POSTER, str(poster))
    client.get_library_items("1")
    client.get_library_items("2")
    assert (_listings(movies), _listings(shows)) == (2, 2)


def test_a_change_on_a_client_that_listed_nothing_asks_plex_for_nothing_more(tmp_path):
    """A webhook job uploads without ever listing a library: the upload stays its only request."""
    client = make_client([])
    client.server.library.sections = lambda: (_ for _ in ()).throw(AssertionError("the libraries are not asked for"))
    poster = tmp_path / "p.png"
    poster.write_bytes(b"poster")
    assert client.upload_image(_listed(101, 1), IMAGE_KIND_POSTER, str(poster))
    assert client.server.calls == [("/library/metadata/101/posters", "post", b"poster")]


def test_a_show_listing_that_could_not_read_its_paths_is_not_kept():
    wire = FakeItem(ratingKey=400, type="show", title="The Wire", full_locations=["/tv/The Wire (2002)"])
    shows = FakeSection(2, "TV", "show", items=[wire])
    client = make_client([shows])
    answer, failures = client.server.query, [RuntimeError("timeout")]

    def query(key, **kwargs):
        if failures:
            raise failures.pop()
        return answer(key, **kwargs)

    client.server.query = query
    assert [i.paths for i in client.get_library_items("2")] == [[]]  # as before: listed, the paths missing
    assert [i.paths for i in client.get_library_items("2")] == [["/tv/The Wire (2002)"]]  # read again, whole this time
    client.get_library_items("2")
    assert _listings(shows) == 2


def test_the_two_libraries_map_is_built_from_the_libraries_already_listed():
    """Finding the titles that sit in two libraries lists every library. One this job has listed
    already is not asked for again; the others are, without their show paths."""
    def where(key, title):
        return {"librarySectionID": key, "librarySectionKey": f"/library/sections/{key}", "librarySectionTitle": title}

    hd = make_movie(ratingKey=101, guid="plex://movie/heat", editionTitle=None)
    uhd = make_movie(ratingKey=201, guid="plex://movie/heat", editionTitle=None, **where(2, "4K Movies"))
    show = FakeItem(ratingKey=301, type="show", title="Done", guid="plex://show/done", guids=[], full_locations=["/tv/Done"], **where(3, "TV Shows"))
    show_4k = FakeItem(ratingKey=401, type="show", title="Done", guid="plex://show/done", guids=[], full_locations=["/4k/Done"], **where(4, "4K TV"))
    sections = [FakeSection(1, "Movies", "movie", [hd]), FakeSection(2, "4K Movies", "movie", [uhd]),
                FakeSection(3, "TV Shows", "show", [show]), FakeSection(4, "4K TV", "show", [show_4k])]
    client = make_client(sections)
    client.SHARED_LOOKUPS = 0  # a big run: the libraries are listed
    heat = client.get_library_items("1")[0]
    done = client.get_library_items("3")[0]
    asked = list(client.server.calls)
    assert sorted(c.item_id for c in client.shared_copies(heat)) == ["101", "201"]
    season = MediaServerItem(item_id="311", item_type="season", title="Season 1", index=1)
    assert sorted(c.item_id for c in client.shared_copies(season, done)) == ["301", "401"]
    assert [_listings(s) for s in sections] == [1, 1, 1, 1] and client.server.calls == asked
    # A library the job changed since it was listed is asked for like the ones never listed.
    client = make_client(sections)
    client.SHARED_LOOKUPS = 0
    heat = client.get_library_items("1")[0]
    client.unlock_images([heat], [IMAGE_KIND_POSTER])
    assert sorted(c.item_id for c in client.shared_copies(heat)) == ["101", "201"]
    assert [_listings(s) for s in sections] == [3, 2, 2, 2]
