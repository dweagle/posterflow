"""Server types, artwork types, image file types, image sources and id providers are named in many files. These fail when one copy drifts from the master lists."""

import ast
import functools
import importlib
import re
from pathlib import Path

import pytest

from models.artwork_drive import ARTWORK_TYPES, ITEM_ARTWORK_TYPES
from services.match_report import REFERENCE_SOURCES
from util.id_providers import ID_PROVIDER_PATTERN, ID_PROVIDERS, NUMERIC_ID_PROVIDERS
from util.image_sources import BROWSE_SOURCES, CANDIDATE_SOURCES, CARD_SOURCES, SQUAREART_SOURCES
from util.image_types import IMAGE_CONTENT_TYPES, IMAGE_EXTENSIONS, SOURCE_EXTENSIONS
from util.media_server import types as server_types
from util.media_server.client import MediaServerClient, create_media_server_client
from util.media_server.types import CAP_SQUAREART, SERVER_CAPABILITIES, SERVER_TYPES
from util.poster_settings import ASSET_TYPES

BACKEND = Path(__file__).resolve().parent.parent
FRONTEND = BACKEND.parent / "frontend" / "src"

IMAGE_KINDS = {name: value for name, value in vars(server_types).items() if name.startswith("IMAGE_KIND_")}
FAMILIES = {"server": SERVER_TYPES, "artwork": ARTWORK_TYPES}
MASTERS = {"server": "util/media_server/types.py", "artwork": "models/artwork_drive.py"}

# Each client's map of image kind to the server's own name for it
UPLOAD_MAPS = {"plex": "UPLOAD_ENDPOINTS", "jellyfin": "IMAGE_TYPE_MAP", "tofa": "IMAGE_TYPE_MAP"}

ITEM = tuple(sorted(ITEM_ARTWORK_TYPES))
IMAGE_TYPE_NAMES = {extension.lstrip(".") for extension in IMAGE_EXTENSIONS}

# Lists and maps in backend code that name only some of the types. A new one should read the master list.
KNOWN_PARTIAL_LISTS = {
    "server": {},
    "artwork": {
        # what a server or a source takes, said in its own file
        "services/plex_bundles.py": [ITEM],
        "services/tvdb.py": [("background", "logo")],
        "util/media_server/jellyfin.py": [("background", "logo")],
        "util/media_server/plex.py": [ITEM, ITEM],
        "util/media_server/tofa.py": [("background", "logo"), ("background", "logo")],
        # the master list of per-title types
        "models/artwork_drive.py": [ITEM],
        # words in slots and file names, not type lists
        "api/asset_manager.py": [("background", "logo")],
        "services/overlays/server.py": [("background", "logo")],
        # one value for each per-title type
        "api/maker_tools.py": [ITEM],
        "services/artwork_finder.py": [ITEM, ITEM],
        "services/match_report.py": [ITEM],
        "util/posters/scanner.py": [ITEM],
        # the types one step leaves out on purpose
        "api/artwork_finder.py": [("background", "squareart")],
        "services/idarr_runner.py": [("background", "card", "squareart")],
    },
}

# Lists in backend code that spell image file types out by hand. A new one should read the lists in IMAGE_TYPES_MASTER.
IMAGE_TYPES_MASTER = "util/image_types.py"
KNOWN_IMAGE_TYPE_LISTS = {
    # files the app writes itself
    "api/stats.py": [("jpg", "png")],
    "services/gemini_kept.py": [("jpg", "png")],
    # the order the bundled preview poster is looked for
    "api/asset_manager.py": [("jpeg", "jpg", "png", "webp")],
    # Pillow's names for the formats
    "services/gemini_image.py": [("jpeg", "png", "webp")],
}

# Lists in backend code that name image sources by hand. A new one should read the lists in IMAGE_SOURCES_MASTER.
IMAGE_SOURCES_MASTER = "util/image_sources.py"
# TMDB and TheTVDB are id providers too, so a list counts once it names one of these
SOURCE_ONLY_NAMES = set(CANDIDATE_SOURCES) - set(CARD_SOURCES)
KNOWN_IMAGE_SOURCE_LISTS = {
    # the services that hold an API key, not the sources a gallery lists
    "services/rejected_keys.py": [("fanart", "tmdb", "tvdb"), ("fanart", "tmdb", "tvdb")],
}

# Lists in backend code that name id providers by hand, by name or by id field. A new one should read the lists in ID_PROVIDERS_MASTER.
ID_PROVIDERS_MASTER = "util/id_providers.py"
KNOWN_ID_PROVIDER_LISTS = {
    # image sources, which TMDB and TheTVDB are too
    "util/image_sources.py": [("tmdb", "tvdb"), ("tmdb", "tvdb")],
    # the catalogs a match report looks a title up in, in the order it lists them
    "services/match_report.py": [("tmdb", "tvdb")],
    # the columns of an exported file, and the fields read back from a saved answer
    "api/idarr.py": [("imdb", "tmdb", "tvdb")],
    "services/idarr_runner.py": [("imdb", "tvdb")],
}

# Lines of backend code that spell id providers out as a choice in a pattern (a|b). A new one should read ID_PROVIDER_PATTERN.
KNOWN_ID_PROVIDER_PATTERNS = {
    # Radarr and Sonarr's own tags, which also name TVmaze
    "services/arr_renamer.py": 1,
    # the names kept images are filed under
    "services/gemini_kept.py": 1,
    # an id typed into an overlay's list
    "services/overlays/lookups.py": 1,
    # the ids Plex's HAMA agent writes
    "util/media_server/plex.py": 1,
}


def _named(node: ast.AST | None) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Name):
        return IMAGE_KINDS.get(node.id)
    return None


@functools.cache
def _backend_lists(maps: bool = True) -> tuple[tuple[str, tuple[ast.AST | None, ...]], ...]:
    """Every list, set or map written out in backend code, as (file, members). `maps=False` leaves the maps out."""
    found = []
    for path in sorted(BACKEND.rglob("*.py")):
        relative = path.relative_to(BACKEND)
        if relative.parts[0] in ("tests", "alembic"):
            continue
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Dict):
                if maps:
                    found.append((relative.as_posix(), tuple(node.keys)))
            elif isinstance(node, (ast.Tuple, ast.List, ast.Set)):
                found.append((relative.as_posix(), tuple(node.elts)))
    return tuple(found)


def _partial_lists(family: tuple[str, ...]) -> dict[str, list[tuple[str, ...]]]:
    """Every list, set or map in backend code that names two or more of the family but not all of it."""
    found: dict[str, list[tuple[str, ...]]] = {}
    for path, members in _backend_lists():
        named = {_named(member) for member in members} & set(family)
        if 2 <= len(named) < len(family):
            found.setdefault(path, []).append(tuple(sorted(named)))
    return {path: sorted(lists) for path, lists in found.items()}


def _image_type_lists() -> dict[str, list[tuple[str, ...]]]:
    """Every list, set or map in backend code that spells out two or more image file types."""
    found: dict[str, list[tuple[str, ...]]] = {}
    for path, members in _backend_lists():
        named = {str(_named(member) or "").lower().lstrip(".") for member in members} & IMAGE_TYPE_NAMES
        if len(named) >= 2 and path != IMAGE_TYPES_MASTER:
            found.setdefault(path, []).append(tuple(sorted(named)))
    return {path: sorted(lists) for path, lists in found.items()}


def _image_source_lists() -> dict[str, list[tuple[str, ...]]]:
    """Every list, set or map in backend code that names two or more image sources."""
    found: dict[str, list[tuple[str, ...]]] = {}
    for path, members in _backend_lists():
        named = {_named(member) for member in members} & set(CANDIDATE_SOURCES)
        if len(named) >= 2 and named & SOURCE_ONLY_NAMES and path != IMAGE_SOURCES_MASTER:
            found.setdefault(path, []).append(tuple(sorted(named)))
    return {path: sorted(lists) for path, lists in found.items()}


def _id_provider_lists() -> dict[str, list[tuple[str, ...]]]:
    """Every list or set in backend code that names two or more id providers. A map keyed by them is one record's fields, so maps are left out."""
    found: dict[str, list[tuple[str, ...]]] = {}
    for path, members in _backend_lists(maps=False):
        named = {str(_named(member) or "").removesuffix("_id") for member in members} & set(ID_PROVIDERS)
        if len(named) >= 2 and path != ID_PROVIDERS_MASTER:
            found.setdefault(path, []).append(tuple(sorted(named)))
    return {path: sorted(lists) for path, lists in found.items()}


def _id_provider_patterns() -> dict[str, int]:
    """How many lines of each backend file spell two id providers out as a choice (a|b)."""
    choice = re.compile(rf"(?:{ID_PROVIDER_PATTERN})\|(?:{ID_PROVIDER_PATTERN})", re.IGNORECASE)
    found: dict[str, int] = {}
    for path in sorted(BACKEND.rglob("*.py")):
        relative = path.relative_to(BACKEND)
        if relative.parts[0] in ("tests", "alembic"):
            continue
        lines = sum(1 for line in path.read_text().splitlines() if choice.search(line))
        if lines:
            found[relative.as_posix()] = lines
    return found


def _frontend(path: str, pattern: str) -> list[str]:
    match = re.search(pattern, (FRONTEND / path).read_text())
    assert match, f"{pattern!r} not found in frontend/src/{path}"
    return sorted(re.findall(r"'([^']+)'", match.group(1)))


def _frontend_union(path: str, name: str) -> list[str]:
    return _frontend(path, rf"export type {name} = ([^\n]+)")


def _frontend_list(path: str, name: str) -> list[str]:
    return _frontend(path, rf"export const {name}\b[^=]*= \[([^\]]*)\]")


def _frontend_accept(path: str, marker: str) -> list[str]:
    """The file types of the one file picker in a page that takes `marker`."""
    pickers = [found for found in re.findall(r'accept="([^"]*)"', (FRONTEND / path).read_text()) if marker in found.split(",")]
    assert len(pickers) == 1, f"expected one file picker taking {marker} in frontend/src/{path}, found {len(pickers)}"
    return sorted(pickers[0].split(","))


def _client_class(server_type: str) -> type:
    module = importlib.import_module(f"util.media_server.{server_type}")
    classes = [
        value for value in vars(module).values()
        if isinstance(value, type) and issubclass(value, MediaServerClient) and value.__module__ == module.__name__
    ]
    assert len(classes) == 1, f"util/media_server/{server_type}.py should hold one client class"
    return classes[0]


class _FakeClient:
    connect_status = True

    def __init__(self, *args: object, **kwargs: object) -> None:
        pass


def test_asset_types_are_posters_and_the_artwork_types():
    assert ASSET_TYPES == ("posters", *ARTWORK_TYPES)


def test_item_artwork_types_are_the_artwork_types_without_cards():
    assert ITEM_ARTWORK_TYPES == tuple(kind for kind in ARTWORK_TYPES if kind != "card")


def test_image_kinds_are_poster_and_the_artwork_types():
    assert set(IMAGE_KINDS.values()) == {"poster", *ARTWORK_TYPES}


def test_every_server_type_says_what_it_can_do():
    assert set(SERVER_CAPABILITIES) == set(SERVER_TYPES)


@pytest.mark.parametrize("server_type", SERVER_TYPES)
def test_a_client_reads_its_abilities_from_the_table(server_type):
    client_class = _client_class(server_type)

    assert client_class.server_type == server_type
    assert client_class.capabilities is SERVER_CAPABILITIES[server_type]


@pytest.mark.parametrize("server_type", SERVER_TYPES)
def test_a_client_names_every_image_kind_its_abilities_allow(server_type):
    module = importlib.import_module(f"util.media_server.{server_type}")
    has_squareart = CAP_SQUAREART in SERVER_CAPABILITIES[server_type]
    allowed = {"poster", *(kind for kind in ITEM_ARTWORK_TYPES if kind != "squareart" or has_squareart)}

    assert set(getattr(module, UPLOAD_MAPS[server_type])) == allowed


@pytest.mark.parametrize("server_type", SERVER_TYPES)
def test_every_server_type_has_a_client(server_type, monkeypatch):
    module = importlib.import_module(f"util.media_server.{server_type}")
    monkeypatch.setattr(module, _client_class(server_type).__name__, _FakeClient)

    client = create_media_server_client(
        {"type": server_type, "url": "http://server.invalid", "api_key": "key", "name": "Test"}, app_version="test"
    )

    assert isinstance(client, _FakeClient), f"create_media_server_client builds nothing for '{server_type}'"


def test_frontend_server_types_are_the_backend_server_types():
    assert _frontend_union("utils/mediaServer.ts", "MediaServerType") == sorted(SERVER_TYPES)


def test_frontend_artwork_types_are_the_backend_artwork_types():
    assert _frontend_list("api/artwork_drives.ts", "ARTWORK_TYPES") == sorted(ARTWORK_TYPES)
    assert _frontend_union("api/assetManager.ts", "ArtworkSearchType") == sorted(ARTWORK_TYPES)


def test_frontend_item_artwork_types_are_the_backend_item_artwork_types():
    assert _frontend_union("api/artwork_unmatched.ts", "ArtworkType") == sorted(ITEM_ARTWORK_TYPES)
    assert _frontend_list("api/artwork_drives.ts", "DEFAULT_SYNCED_TYPES") == sorted(ITEM_ARTWORK_TYPES)


@pytest.mark.parametrize("family", sorted(FAMILIES))
def test_a_partial_list_of_types_is_a_known_one(family):
    found = _partial_lists(FAMILIES[family])
    known = {path: sorted(lists) for path, lists in KNOWN_PARTIAL_LISTS[family].items()}
    changed = {
        path: {"found": found.get(path, []), "known": known.get(path, [])}
        for path in sorted(set(found) | set(known))
        if found.get(path, []) != known.get(path, [])
    }

    assert not changed, (
        f"Lists naming only some {family} types changed. A new one should read the list in {MASTERS[family]}, "
        f"or be added to KNOWN_PARTIAL_LISTS if it is meant to be partial; drop an entry whose list is gone: {changed}"
    )


def test_every_image_type_has_a_content_type():
    assert tuple(IMAGE_CONTENT_TYPES) == IMAGE_EXTENSIONS


def test_frontend_file_pickers_take_the_backend_image_types():
    assert _frontend_accept("pages/IDarr.tsx", ".jpg") == sorted(SOURCE_EXTENSIONS)
    assert _frontend_accept("pages/CommunityRequests.tsx", "image/jpeg") == sorted(set(IMAGE_CONTENT_TYPES.values()))


def test_a_list_of_image_file_types_is_a_known_one():
    found = _image_type_lists()
    known = {path: sorted(lists) for path, lists in KNOWN_IMAGE_TYPE_LISTS.items()}
    changed = {
        path: {"found": found.get(path, []), "known": known.get(path, [])}
        for path in sorted(set(found) | set(known))
        if found.get(path, []) != known.get(path, [])
    }

    assert not changed, (
        f"Lists spelling out image file types changed. A new one should read the lists in {IMAGE_TYPES_MASTER}, "
        f"or be added to KNOWN_IMAGE_TYPE_LISTS if it is meant to stand alone; drop an entry whose list is gone: {changed}"
    )


def test_what_a_source_carries_is_said_of_a_source_a_gallery_lists():
    assert set(CARD_SOURCES) <= set(BROWSE_SOURCES)
    assert set(SQUAREART_SOURCES) <= set(BROWSE_SOURCES)
    assert set(BROWSE_SOURCES) <= set(CANDIDATE_SOURCES)


def test_frontend_image_sources_are_the_backend_image_sources():
    assert _frontend_union("api/makerTools.ts", "ImageSource") == sorted(BROWSE_SOURCES)
    assert _frontend_union("api/makerTools.ts", "ArtworkCandidateSource") == sorted(CANDIDATE_SOURCES)
    assert _frontend_union("api/makerTools.ts", "EpisodeStillSource") == sorted(CARD_SOURCES)
    assert _frontend_list("utils/imageSources.ts", "EPISODE_STILL_SOURCES") == sorted(CARD_SOURCES)


def test_a_list_of_image_sources_is_a_known_one():
    found = _image_source_lists()
    known = {path: sorted(lists) for path, lists in KNOWN_IMAGE_SOURCE_LISTS.items()}
    changed = {
        path: {"found": found.get(path, []), "known": known.get(path, [])}
        for path in sorted(set(found) | set(known))
        if found.get(path, []) != known.get(path, [])
    }

    assert not changed, (
        f"Lists naming image sources changed. A new one should read the lists in {IMAGE_SOURCES_MASTER}, "
        f"or be added to KNOWN_IMAGE_SOURCE_LISTS if it is meant to stand alone; drop an entry whose list is gone: {changed}"
    )


def test_numeric_id_providers_are_the_id_providers_without_imdb():
    assert NUMERIC_ID_PROVIDERS == tuple(provider for provider in ID_PROVIDERS if provider != "imdb")


def test_frontend_id_providers_are_the_backend_id_providers():
    assert _frontend_list("utils/idProviders.ts", "ID_PROVIDERS") == sorted(ID_PROVIDERS)
    assert _frontend("components/asset-manager/MatchReportModal.tsx", r"const REFERENCE_SOURCES = \[([^\]]*)\]") == sorted(REFERENCE_SOURCES)


def test_a_list_of_id_providers_is_a_known_one():
    found = _id_provider_lists()
    known = {path: sorted(lists) for path, lists in KNOWN_ID_PROVIDER_LISTS.items()}
    changed = {
        path: {"found": found.get(path, []), "known": known.get(path, [])}
        for path in sorted(set(found) | set(known))
        if found.get(path, []) != known.get(path, [])
    }

    assert not changed, (
        f"Lists naming id providers changed. A new one should read the lists in {ID_PROVIDERS_MASTER}, "
        f"or be added to KNOWN_ID_PROVIDER_LISTS if it is meant to stand alone; drop an entry whose list is gone: {changed}"
    )


def test_a_pattern_naming_id_providers_is_a_known_one():
    found = _id_provider_patterns()
    changed = {
        path: {"found": found.get(path, 0), "known": KNOWN_ID_PROVIDER_PATTERNS.get(path, 0)}
        for path in sorted(set(found) | set(KNOWN_ID_PROVIDER_PATTERNS))
        if found.get(path, 0) != KNOWN_ID_PROVIDER_PATTERNS.get(path, 0)
    }

    assert not changed, (
        f"Patterns spelling id providers out changed. A new one should read ID_PROVIDER_PATTERN in {ID_PROVIDERS_MASTER}, "
        f"or be counted in KNOWN_ID_PROVIDER_PATTERNS if it is meant to stand alone; lower a count whose pattern is gone: {changed}"
    )
