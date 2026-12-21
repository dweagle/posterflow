"""Server types, artwork types, image file types, image sources, id providers and media types (under the server's, a run's and TMDB's names) are named in many files. These fail when one copy drifts from the master lists."""

import ast
import functools
import importlib
import json
import re
import typing
from pathlib import Path

import pytest

from api import community as community_api, drives as drives_api, stats as stats_api
from models.artwork_drive import ARTWORK_TYPES, ITEM_ARTWORK_TYPES
from models.idarr import normalize_idarr_asset_type
from services import community_reconcile
from services.match_report import REFERENCE_SOURCES
from services.overlays import base as overlay_base
from util.id_providers import ID_PROVIDER_PATTERN, ID_PROVIDERS, NUMERIC_ID_PROVIDERS, SEASON_PROVIDERS
from util.image_sources import BROWSE_SOURCES, CANDIDATE_SOURCES, CARD_SOURCES, SQUAREART_SOURCES
from util.image_types import IMAGE_CONTENT_TYPES, IMAGE_EXTENSIONS, SOURCE_EXTENSIONS
from util.media_server import jellyfin, plex, tofa, types as server_types
from util.media_server.client import MediaServerClient, create_media_server_client
from util.media_server.types import CAP_SQUAREART, SERVER_CAPABILITIES, SERVER_TYPES
from util.media_types import LIBRARY_KINDS, LIBRARY_TYPES, MEDIA_GROUPS, SHOW_PART_TYPES, TITLE_KINDS, TITLE_TYPES, TMDB_TYPES
from util.poster_settings import ASSET_TYPES
from util.poster_styles import CUSTOM_STYLE, DRIVE_STYLES, POSTER_STYLES, style_tag

BACKEND = Path(__file__).resolve().parent.parent
FRONTEND = BACKEND.parent / "frontend" / "src"
SUPABASE_FUNCTIONS = BACKEND.parent / "supabase" / "functions"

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
        "api/maker_export.py": [ITEM],
        "services/artwork_finder.py": [ITEM, ITEM],
        "services/match_report.py": [ITEM],
        "util/posters/scanner.py": [ITEM],
        # what a kept Gemini result is filed as, which a poster is too
        "services/gemini_kept.py": [("background", "logo")],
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

# Lists in backend code that name a media server's types by hand. A new one should read the lists in MEDIA_TYPES_MASTER.
MEDIA_TYPES_MASTER = "util/media_types.py"
SERVER_TYPE_NAMES = {*TITLE_TYPES, *SHOW_PART_TYPES}
# Words from the app's other names for these kinds: run groups and TMDB. A list holding one is not a list of server types
OTHER_MEDIA_WORDS = {"movies", "shows", "collections", "seasons", "episodes", "tv"}
KNOWN_SERVER_TYPE_LISTS = {
    # what a community request can be for, which a season and a person are too
    "api/community.py": [("collection", "movie", "season", "show"), ("collection", "movie", "season", "show")],
    "api/community_maker.py": [("collection", "movie", "season", "show"), ("season", "show")],
    # titles with no seasons or episodes of their own, and a filter where the title found can be of another kind
    "services/asset_upload.py": [("collection", "movie"), ("collection", "movie"), ("collection", "show")],
    # a title's export, as against a person's
    "services/maker_export_picker.py": [("movie", "season", "show")],
    # TheTVDB's own record types
    "services/tvdb.py": [("episode", "season")],
    # items that hold a video file, and items that hold episodes
    "util/media_server/jellyfin.py": [("episode", "movie"), ("season", "show")],
}
# Lists and maps in backend code that name the run groups by hand. A new one should read the lists in MEDIA_TYPES_MASTER.
KNOWN_GROUP_LISTS = {
    # the upload report's counts, which count seasons as well
    "modules/upload.py": [("collections", "movies", "shows"), ("collections", "movies", "shows")],
    # the order a rename goes through the groups: collections first
    "services/asset_renamer.py": [("collections", "movies", "shows")],
    # upload counts with seasons, what Radarr and Sonarr hold, and where a collection poster must not have gone
    "services/asset_upload.py": [("collections", "movies", "shows"), ("movies", "shows"), ("movies", "shows")],
    # the library types a group's titles sit in
    "services/match_report.py": [("collections", "movies", "shows")],
    # counters that differ by group, and a result that holds shows alone
    "services/unmatched_assets.py": [("collections", "movies", "shows"), ("collections", "movies", "shows")],
}
# Lists and maps in backend code that name TMDB's types by hand. A new one should read the lists in MEDIA_TYPES_MASTER.
KNOWN_TMDB_TYPE_LISTS = {
    # Apple's names for a movie and a show
    "services/apple_tv.py": [("movie", "tv")],
    # the two rating tables, their labels and their unrated keys
    "services/overlays/types/content_rating.py": [("movie", "tv"), ("movie", "tv"), ("movie", "tv")],
    # TMDB's parameter that keeps a search for each kind to a year
    "services/tmdb.py": [("movie", "tv")],
    # Tofa's own names for the kind a library is
    "util/media_server/tofa.py": [("movie", "tv")],
}
# Lines that spell TMDB's types out as a choice (a|b): one docstring
KNOWN_TMDB_TYPE_PATTERNS = {"services/artwork_finder.py": 1}
# How many lists and maps in each backend file name one kind of title under two of its names, to read any spelling of it
KNOWN_SPELLING_LISTS = {
    "models/idarr.py": 3,
    "services/community_reconcile.py": 3,
    "services/idarr_runner.py": 6,
    "services/overlays/lookups.py": 1,
    "util/media_server/jellyfin.py": 1,
    "util/media_server/plex.py": 2,
    "util/media_server/tofa.py": 2,
}
# How many lines of each backend file write "series" in quotes. The app calls a show "show" and its group "shows";
# "series" is another service's word for one, or a kind of finale.
KNOWN_SERIES_WORDS = {
    # Sonarr's webhook payload, and Jellyfin's item type
    "modules/upload.py": 5,
    # what Sonarr holds, in the tools' wording and settings
    "services/arr_renamer.py": 4,
    "services/arr_upgrader.py": 5,
    # the log's name for a fanart.tv lookup
    "services/fanart.py": 1,
    # a series finale
    "services/overlays/finales.py": 4,
    "services/overlays/lookups.py": 1,
    "services/overlays/rules.py": 1,
    "services/overlays/types/status.py": 1,
    # TheTVDB's search type
    "services/tvdb.py": 1,
}
# How many maps in each backend file turn one name of a kind of title into another of its names. A new one should read the maps in MEDIA_TYPES_MASTER.
KNOWN_NAME_MAPS = {
    # the label of the movie rating table
    "services/overlays/types/content_rating.py": 1,
    # a server's own names for a library, and the spellings its client reads
    "util/media_server/jellyfin.py": 1,
    "util/media_server/plex.py": 1,
    "util/media_server/tofa.py": 2,
}

POSTER_STYLES_MASTER = "util/poster_styles.py"
FRONTEND_POSTER_STYLES_MASTER = "utils/posterStyles.ts"
# The types written from the backend's models, its style list among them
GENERATED_TYPES = "api/generated/"
# Lists, sets or maps in backend code that name two or more poster styles by hand. None is meant to
KNOWN_STYLE_LISTS: dict[str, list[tuple[str, ...]]] = {}
# How many lines of each frontend file name two poster styles in quotes. None is meant to
KNOWN_FRONTEND_STYLE_LINES: dict[str, int] = {}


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


def _server_type_lists() -> dict[str, list[tuple[str, ...]]]:
    """Every list or set in backend code that names two or more media server types and none of the app's other names for a media kind."""
    found: dict[str, list[tuple[str, ...]]] = {}
    for path, members in _backend_lists(maps=False):
        words = {_named(member) for member in members}
        named = words & SERVER_TYPE_NAMES
        if len(named) >= 2 and not words & OTHER_MEDIA_WORDS and path != MEDIA_TYPES_MASTER:
            found.setdefault(path, []).append(tuple(sorted(named)))
    return {path: sorted(lists) for path, lists in found.items()}


def _group_lists() -> dict[str, list[tuple[str, ...]]]:
    """Every list, set or map in backend code made up of two or more run groups, with or without the parts of a show. One with other members is a record."""
    found: dict[str, list[tuple[str, ...]]] = {}
    for path, members in _backend_lists():
        words = {_named(member) for member in members}
        groups = words & set(MEDIA_GROUPS)
        if len(groups) >= 2 and words <= {*MEDIA_GROUPS, "seasons", "episodes"} and path != MEDIA_TYPES_MASTER:
            found.setdefault(path, []).append(tuple(sorted(groups)))
    return {path: sorted(lists) for path, lists in found.items()}


def _reads_spellings(words: set[str | None]) -> bool:
    return any(len(words & set(kind)) >= 2 for kind in TITLE_KINDS)


def _spelling_lists() -> dict[str, int]:
    """How many lists, sets and maps in each backend file name one kind of title under two of its names."""
    found: dict[str, int] = {}
    for path, members in _backend_lists():
        if path != MEDIA_TYPES_MASTER and _reads_spellings({_named(member) for member in members}):
            found[path] = found.get(path, 0) + 1
    return found


def _name_maps() -> dict[str, int]:
    """How many maps in each backend file turn one name of a kind of title into another of its names."""
    found: dict[str, int] = {}
    for path in sorted(BACKEND.rglob("*.py")):
        relative = path.relative_to(BACKEND)
        if relative.parts[0] in ("tests", "alembic") or relative.as_posix() == MEDIA_TYPES_MASTER:
            continue
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Dict) and any(_reads_spellings({_named(key), _named(value)}) for key, value in zip(node.keys, node.values)):
                found[relative.as_posix()] = found.get(relative.as_posix(), 0) + 1
    return found


def _tmdb_type_lists() -> dict[str, list[tuple[str, ...]]]:
    """Every list, set or map in backend code that names a show as TMDB does, beside another of TMDB's types. A list of spellings is counted on its own."""
    found: dict[str, list[tuple[str, ...]]] = {}
    for path, members in _backend_lists():
        words = {_named(member) for member in members}
        named = words & set(TMDB_TYPES)
        if len(named) >= 2 and "tv" in named and not _reads_spellings(words) and path != MEDIA_TYPES_MASTER:
            found.setdefault(path, []).append(tuple(sorted(named)))
    return {path: sorted(lists) for path, lists in found.items()}


def _id_provider_patterns() -> dict[str, int]:
    """How many lines of each backend file spell two id providers out as a choice (a|b)."""
    return _choice_patterns(ID_PROVIDER_PATTERN)


def _choice_patterns(names: str) -> dict[str, int]:
    """How many lines of each backend file spell two of the names out as a choice (a|b)."""
    return _lines_with(re.compile(rf"(?:{names})\|(?:{names})", re.IGNORECASE))


def _lines_with(pattern: re.Pattern[str]) -> dict[str, int]:
    """How many lines of each backend file the pattern is found in."""
    found: dict[str, int] = {}
    for path in sorted(BACKEND.rglob("*.py")):
        relative = path.relative_to(BACKEND)
        if relative.parts[0] in ("tests", "alembic"):
            continue
        lines = sum(1 for line in path.read_text().splitlines() if pattern.search(line))
        if lines:
            found[relative.as_posix()] = lines
    return found


def _style_name(text: str | None) -> str | None:
    """The poster style a word names: its name in any case, or its request tag."""
    word = str(text or "").strip().lower().removesuffix(" style")
    return word if word in {style.lower() for style in DRIVE_STYLES} else None


def _style_lists() -> dict[str, list[tuple[str, ...]]]:
    """Every list, set or map in backend code that names two or more poster styles."""
    found: dict[str, list[tuple[str, ...]]] = {}
    for path, members in _backend_lists():
        named = {_style_name(_named(member)) for member in members} - {None}
        if len(named) >= 2 and path != POSTER_STYLES_MASTER:
            found.setdefault(path, []).append(tuple(sorted(named)))
    return {path: sorted(lists) for path, lists in found.items()}


def _frontend_style_lines() -> dict[str, int]:
    """How many lines of each frontend file name two poster styles in quotes. Comments are left out."""
    quoted = re.compile(r"""['"`]((?:%s)(?: Style)?)['"`]""" % "|".join(DRIVE_STYLES), re.IGNORECASE)
    found: dict[str, int] = {}
    for path in sorted(FRONTEND.rglob("*.ts*")):
        relative = path.relative_to(FRONTEND).as_posix()
        if relative == FRONTEND_POSTER_STYLES_MASTER or relative.startswith(GENERATED_TYPES):
            continue
        code = (re.split(r"(?:^|\s)//", line, maxsplit=1)[0] for line in path.read_text().splitlines())
        lines = sum(1 for line in code if len({_style_name(word) for word in quoted.findall(line)}) >= 2)
        if lines:
            found[relative] = lines
    return found


def _function_tags(function: str) -> set[str]:
    """The style tags a Supabase function takes."""
    match = re.search(r"const STYLE_TAGS = new Set\(\[([^\]]*)\]\)", (SUPABASE_FUNCTIONS / function / "index.ts").read_text())
    assert match, f"STYLE_TAGS not found in supabase/functions/{function}/index.ts"
    return set(re.findall(r"'([^']+)'", match.group(1)))


def _frontend(path: str, pattern: str) -> list[str]:
    match = re.search(pattern, (FRONTEND / path).read_text())
    assert match, f"{pattern!r} not found in frontend/src/{path}"
    return sorted(re.findall(r"'([^']+)'", match.group(1)))


def _frontend_union(path: str, name: str) -> list[str]:
    return _frontend(path, rf"export type {name} = ([^\n]+)")


def _frontend_list(path: str, name: str) -> list[str]:
    return _frontend(path, rf"export const {name}\b[^=]*= \[([^\]]*)\]")


def _frontend_field_union(path: str, name: str) -> list[str]:
    """The values of a frontend type that reads one field of a model written from the backend's."""
    reads = re.search(rf"export type {name} = (\w+)\['(\w+)'\]", (FRONTEND / path).read_text())
    assert reads, f"{name} in frontend/src/{path} no longer reads a field of a generated model"
    model, field = reads.groups()
    return _frontend(GENERATED_TYPES + "apiTypes.ts", rf"export interface {model} \{{[^}}]*?\n  {field}: ([^\n]+)")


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
    # the search's types reach the frontend through the search answer's own model
    assert typing.get_args(stats_api.ArtworkSearchItem.model_fields["artwork_type"].annotation) == ARTWORK_TYPES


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
    assert _frontend_field_union("api/makerTools.ts", "ArtworkCandidateSource") == sorted(CANDIDATE_SOURCES)
    assert _frontend_field_union("api/makerTools.ts", "EpisodeStillSource") == sorted(CARD_SOURCES)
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


def test_a_season_list_comes_from_an_id_provider_and_the_season_answer_names_them():
    from api.maker_images import TmdbTvDetails

    assert set(SEASON_PROVIDERS) <= set(ID_PROVIDERS)
    assert typing.get_args(TmdbTvDetails.model_fields["season_source"].annotation) == SEASON_PROVIDERS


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


def test_overlay_media_types_are_the_title_types():
    assert (overlay_base.MEDIA_MOVIE, overlay_base.MEDIA_SHOW, overlay_base.MEDIA_COLLECTION) == TITLE_TYPES


def test_plex_knows_every_server_type():
    assert set(plex.PLEX_TYPE_DIRS) == SERVER_TYPE_NAMES
    assert set(plex.PlexClient._TYPE_NUMBERS) == SERVER_TYPE_NAMES


def test_jellyfin_and_tofa_name_their_libraries_by_the_library_types():
    assert set(jellyfin.LIBRARY_TYPE_MAP.values()) == set(LIBRARY_TYPES)
    assert set(tofa.KIND_MAP.values()) == set(LIBRARY_TYPES)


def test_frontend_title_types_are_the_backend_title_types():
    assert _frontend_list("utils/mediaTypes.ts", "TITLE_TYPES") == sorted(TITLE_TYPES)


def test_a_list_of_server_types_is_a_known_one():
    found = _server_type_lists()
    known = {path: sorted(lists) for path, lists in KNOWN_SERVER_TYPE_LISTS.items()}
    changed = {
        path: {"found": found.get(path, []), "known": known.get(path, [])}
        for path in sorted(set(found) | set(known))
        if found.get(path, []) != known.get(path, [])
    }

    assert not changed, (
        f"Lists naming media server types changed. A new one should read the lists in {MEDIA_TYPES_MASTER}, "
        f"or be added to KNOWN_SERVER_TYPE_LISTS if it is meant to stand alone; drop an entry whose list is gone: {changed}"
    )


@pytest.mark.parametrize("aliases", [plex.MEDIA_TYPE_TO_SECTION_TYPE, jellyfin.MEDIA_TYPE_TO_ITEM_KINDS, tofa.MEDIA_TYPE_PARAMS])
def test_a_server_client_reads_a_kinds_other_names_as_its_title_type(aliases):
    for kind in LIBRARY_KINDS:
        assert aliases[kind.group] == aliases[kind.title_type]


def test_community_reads_every_name_of_a_kind_as_its_title_type():
    for kind in TITLE_KINDS:
        assert {community_reconcile._norm_group(name) for name in kind} == {kind.title_type}


def test_frontend_media_groups_are_the_backend_media_groups():
    assert _frontend_union("utils/mediaTypes.ts", "MediaGroup") == sorted(MEDIA_GROUPS)


def test_no_pattern_spells_the_groups_out():
    assert not _choice_patterns("|".join(MEDIA_GROUPS)), f"A pattern of run groups should be built from MEDIA_GROUPS in {MEDIA_TYPES_MASTER}"


def test_a_list_of_groups_is_a_known_one():
    found = _group_lists()
    known = {path: sorted(lists) for path, lists in KNOWN_GROUP_LISTS.items()}
    changed = {
        path: {"found": found.get(path, []), "known": known.get(path, [])}
        for path in sorted(set(found) | set(known))
        if found.get(path, []) != known.get(path, [])
    }

    assert not changed, (
        f"Lists naming run groups changed. A new one should read the lists in {MEDIA_TYPES_MASTER}, "
        f"or be added to KNOWN_GROUP_LISTS if it is meant to stand alone; drop an entry whose list is gone: {changed}"
    )


def test_idarr_reads_every_name_of_a_kind_as_its_title_type():
    for kind in TITLE_KINDS:
        assert {normalize_idarr_asset_type(name) for name in kind} == {kind.title_type}


def test_a_quoted_series_is_a_known_one():
    found = _lines_with(re.compile(r"""["']series["']"""))
    assert found == KNOWN_SERIES_WORDS, (
        f'The app names a show "show" and its group "shows" ({MEDIA_TYPES_MASTER}). Count a new "series" in KNOWN_SERIES_WORDS '
        f"only where it is another service's word or a finale; lower a count whose line is gone: {found}"
    )


def test_no_code_names_a_show_by_idarrs_old_name():
    """IDarr's saved data names a show as the media server does, so nothing reads the old name."""
    sources = [path for path in BACKEND.rglob("*.py") if path.relative_to(BACKEND).parts[0] not in ("tests", "alembic")]
    sources += [path for path in FRONTEND.rglob("*.ts*")]
    assert [path for path in sources if "tv_series" in path.read_text()] == []


def test_frontend_tmdb_types_are_the_backend_ones():
    assert _frontend_list("utils/mediaTypes.ts", "TMDB_TYPES") == sorted(TMDB_TYPES)


def test_a_pattern_naming_tmdb_types_is_a_known_one():
    found = _choice_patterns("|".join(TMDB_TYPES))
    assert found == KNOWN_TMDB_TYPE_PATTERNS, f"A pattern of TMDB types should be built from TMDB_TYPES in {MEDIA_TYPES_MASTER}: {found}"


def test_a_list_of_spellings_is_a_known_one():
    found = _spelling_lists()
    assert found == KNOWN_SPELLING_LISTS, (
        "Lists naming one kind of title under two of its names changed. Count a new one in KNOWN_SPELLING_LISTS, "
        f"and lower a count whose list is gone: {found}"
    )


def test_a_map_between_names_of_a_kind_is_a_known_one():
    found = _name_maps()
    assert found == KNOWN_NAME_MAPS, (
        f"Maps from one name of a kind of title to another changed. A new one should read the maps in {MEDIA_TYPES_MASTER}, "
        f"or be counted in KNOWN_NAME_MAPS if it is meant to stand alone; lower a count whose map is gone: {found}"
    )


def test_a_list_of_tmdb_types_is_a_known_one():
    found = _tmdb_type_lists()
    known = {path: sorted(lists) for path, lists in KNOWN_TMDB_TYPE_LISTS.items()}
    changed = {
        path: {"found": found.get(path, []), "known": known.get(path, [])}
        for path in sorted(set(found) | set(known))
        if found.get(path, []) != known.get(path, [])
    }

    assert not changed, (
        f"Lists naming TMDB's types changed. A new one should read the lists in {MEDIA_TYPES_MASTER}, "
        f"or be added to KNOWN_TMDB_TYPE_LISTS if it is meant to stand alone; drop an entry whose list is gone: {changed}"
    )


def test_drive_styles_are_the_poster_styles_and_custom():
    assert DRIVE_STYLES == (*POSTER_STYLES, CUSTOM_STYLE)
    assert typing.get_args(drives_api.DriveStyle) == DRIVE_STYLES


def test_frontend_poster_styles_are_the_backend_ones_in_the_same_order():
    """The order counts: the first style is the default, and wins when a request names both."""
    master = (FRONTEND / FRONTEND_POSTER_STYLES_MASTER).read_text()
    styles = re.search(r"export const POSTER_STYLES = \[([^\]]*)\]", master)
    assert styles and tuple(re.findall(r"'([^']+)'", styles.group(1))) == POSTER_STYLES
    assert f"export const DRIVE_STYLES = [...POSTER_STYLES, '{CUSTOM_STYLE}'] as const" in master
    assert "`${style} Style`" in master and style_tag("X") == "X Style"


def test_a_list_of_poster_styles_is_a_known_one():
    found = _style_lists()
    assert found == KNOWN_STYLE_LISTS, (
        f"Lists naming poster styles changed. A new one should read the lists in {POSTER_STYLES_MASTER}, "
        f"or be added to KNOWN_STYLE_LISTS if it is meant to stand alone: {found}"
    )


def test_no_frontend_line_lists_the_poster_styles():
    found = _frontend_style_lines()
    assert found == KNOWN_FRONTEND_STYLE_LINES, (
        f"Frontend lines naming two poster styles changed. A new one should read frontend/src/{FRONTEND_POSTER_STYLES_MASTER}, "
        f"or be counted in KNOWN_FRONTEND_STYLE_LINES if it is meant to stand alone: {found}"
    )


@pytest.mark.parametrize("style", POSTER_STYLES)
def test_a_request_is_read_by_its_style_name_or_its_tag(style):
    assert community_api._request_style([style]) == style
    assert community_api._request_style([style_tag(style)]) == style


def test_every_preset_drive_has_a_poster_style():
    drives = json.loads((BACKEND / "assets" / "drives.json").read_text())["drives"]
    assert {drive["style_type"] for drive in drives} <= set(POSTER_STYLES)


def test_the_community_functions_take_every_poster_style():
    """The Supabase functions are deployed apart from the app and keep their own lists."""
    names, tags = set(POSTER_STYLES), {style_tag(style) for style in POSTER_STYLES}
    requests, list_items = _function_tags("submit-request"), _function_tags("submit-list-items")
    assert names | tags <= requests and {tag for tag in requests if tag.endswith(" Style")} == tags
    assert names <= list_items
    forum_tags = (SUPABASE_FUNCTIONS / "notify-discord" / "index.ts").read_text()
    assert all(f"'{style_tag(style)}': 'DISCORD_TAG_{style}'" in forum_tags for style in POSTER_STYLES)
