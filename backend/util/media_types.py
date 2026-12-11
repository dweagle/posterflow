"""The kinds of title on a media server, under each name the app has for them. Every other list of them reads these."""
from typing import NamedTuple


class TitleKind(NamedTuple):
    title_type: str  # the media server's name for one title
    group: str  # the group a run sorts its titles into
    tmdb: str  # TMDB's name


TITLE_KINDS = (
    #         one title     group          TMDB
    TitleKind("movie",      "movies",      "movie"),
    TitleKind("show",       "shows",       "tv"),
    TitleKind("collection", "collections", "collection"),
)
# The kinds a library can be. A collection sits inside a movie or show library
LIBRARY_KINDS = tuple(kind for kind in TITLE_KINDS if kind.title_type != "collection")

TITLE_TYPES = tuple(kind.title_type for kind in TITLE_KINDS)
LIBRARY_TYPES = tuple(kind.title_type for kind in LIBRARY_KINDS)
# The parts of a show, which carry images of their own
SHOW_PART_TYPES = ("season", "episode")

# The groups a run sorts titles into
MEDIA_GROUPS = tuple(kind.group for kind in TITLE_KINDS)
LIBRARY_GROUPS = tuple(kind.group for kind in LIBRARY_KINDS)
GROUP_TITLE_TYPES = {kind.group: kind.title_type for kind in TITLE_KINDS}
TITLE_GROUPS = {kind.title_type: kind.group for kind in TITLE_KINDS}

TMDB_TYPES = tuple(kind.tmdb for kind in TITLE_KINDS)
TMDB_LIBRARY_TYPES = tuple(kind.tmdb for kind in LIBRARY_KINDS)
GROUP_TMDB_TYPES = {kind.group: kind.tmdb for kind in TITLE_KINDS}
TITLE_TMDB_TYPES = {kind.title_type: kind.tmdb for kind in TITLE_KINDS}
TMDB_TITLE_TYPES = {kind.tmdb: kind.title_type for kind in TITLE_KINDS}
