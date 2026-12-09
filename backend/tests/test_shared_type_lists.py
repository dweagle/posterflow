"""Server types and artwork types are named in many files. These fail when one copy drifts from the master lists."""

import ast
import importlib
import re
from pathlib import Path

import pytest

from models.artwork_drive import ARTWORK_TYPES, ITEM_ARTWORK_TYPES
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
        "api/poster_manager.py": [("background", "logo")],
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


def _named(node: ast.AST | None) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Name):
        return IMAGE_KINDS.get(node.id)
    return None


def _partial_lists(family: tuple[str, ...]) -> dict[str, list[tuple[str, ...]]]:
    """Every list, set or map in backend code that names two or more of the family but not all of it."""
    found: dict[str, list[tuple[str, ...]]] = {}
    for path in sorted(BACKEND.rglob("*.py")):
        relative = path.relative_to(BACKEND)
        if relative.parts[0] in ("tests", "alembic"):
            continue
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Dict):
                members = node.keys
            elif isinstance(node, (ast.Tuple, ast.List, ast.Set)):
                members = node.elts
            else:
                continue
            named = {_named(member) for member in members} & set(family)
            if 2 <= len(named) < len(family):
                found.setdefault(relative.as_posix(), []).append(tuple(sorted(named)))
    return {path: sorted(lists) for path, lists in found.items()}


def _frontend(path: str, pattern: str) -> list[str]:
    match = re.search(pattern, (FRONTEND / path).read_text())
    assert match, f"{pattern!r} not found in frontend/src/{path}"
    return sorted(re.findall(r"'([^']+)'", match.group(1)))


def _frontend_union(path: str, name: str) -> list[str]:
    return _frontend(path, rf"export type {name} = ([^\n]+)")


def _frontend_list(path: str, name: str) -> list[str]:
    return _frontend(path, rf"export const {name}\b[^=]*= \[([^\]]*)\]")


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
    assert _frontend_union("api/posterManager.ts", "ArtworkSearchType") == sorted(ARTWORK_TYPES)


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
