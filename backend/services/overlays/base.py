"""Overlay building blocks shared by every overlay type.

An overlay type is a small module under services/overlays/types/ that decides WHAT to draw
for an item (a badge) — the engine decides WHEN (pipeline placement, tracking) and the
renderer decides HOW (fonts, backdrop, position). Placement follows Kometa's overlay
vocabulary (horizontal/vertical align + offset, back_*, font_*) in the space of what the
overlay badges (its canvas): 1000x1500 for a poster, 1920x1080 for an episode card.
"""

from __future__ import annotations

import os
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from services.text_logo import _resolve_font
from util.media_types import SHOW_PART_TYPES


MEDIA_MOVIE = "movie"
MEDIA_SHOW = "show"
MEDIA_COLLECTION = "collection"  # never badged: no overlay type targets a collection

# Where a badge can apply. "season" = a show's season poster (its own slot).
TARGET_MOVIE = "movie"
TARGET_SHOW = "show"
TARGET_COLLECTION = "collection"  # a collection poster; nothing targets it
TARGET_SEASON = "season"
TARGET_EPISODE = "episode"  # an episode's card (16:9)
POSTER_TARGETS = (TARGET_MOVIE, TARGET_SHOW, TARGET_SEASON)

# What an overlay badges, and the space its placement is measured in.
CANVAS_POSTER = "poster"
CANVAS_CARD = "card"
CANVAS_SIZES: Dict[str, tuple] = {CANVAS_POSTER: (1000, 1500), CANVAS_CARD: (1920, 1080)}
POSTER_SPACE, CARD_SPACE = "1000x1500 poster", "1920x1080 card"  # how a help text names each


def canvas_of(overlay: Any) -> str:
    """The canvas of an overlay definition (a poster unless it says card)."""
    return CANVAS_CARD if isinstance(overlay, dict) and overlay.get("canvas") == CANVAS_CARD else CANVAS_POSTER


def keeps_in_crop(overlay: Any) -> bool:
    """Are a card overlay's badges moved inside what a server's cropped view of a card shows
    (MediaServerClient.card_crop)? Yes, unless the overlay says no."""
    value = overlay.get("keep_in_crop", True) if isinstance(overlay, dict) else True
    return value if isinstance(value, bool) else str(value).lower() != "false"


H_ALIGNS = ("left", "center", "right")
V_ALIGNS = ("top", "center", "bottom")

# Fonts that no longer ship: a placement naming one takes the bundled font beside it, unless
# the user's own copy is in config/artwork/fonts.
RETIRED_FONTS = {"AvenirNextLTPro-Bold": "AlbertSans-Black"}

# Kometa-style placement defaults, in 1000x1500 poster space.
DEFAULT_PLACEMENT: Dict[str, Any] = {
    "horizontal_align": "center",
    "horizontal_offset": 0,
    "vertical_align": "top",
    "vertical_offset": 35,
    "font": "RobotoCondensed-Variable",
    "font_weight": "SemiBold",
    "font_size": 48,
    "font_color": "#FFFFFF",
    "letter_spacing": 6,
    "stroke_width": 0,
    "stroke_color": "#000000",
    "back_enabled": True,     # False = text only (nothing behind the text)
    "back_style": "solid",    # solid = flat box; gradient = the box takes a gradient; band = full-width fade from an edge of the poster, no box
    "back_color": "#000000B3",
    "back_padding": 15,
    "back_min_width": 0,      # box at least this wide (reference px) so short and long texts match; 0 = fit the text
    "back_max_width": 0,      # box at most this wide: text that would overflow is shrunk for that badge only; 0 = no limit
    "back_radius": 15,
    "back_line_color": "#FFFFFFFF",
    "back_line_width": 0,
    "gradient_start": "#0000008C",  # gradient/band styles fade this (black, 55%) to transparent; "" = the badge's backdrop color
    "gradient_mode": "center",      # gradient box: linear (along gradient_angle) or center (solid box glowing out past its edges)
    "gradient_angle": 90,           # linear: CSS-style degrees, 0 = to top, 90 = to right, 180 = to bottom
    "gradient_spread": 20,          # center: how far the glow reaches past the box, reference px
    # band: solid side `gradient_band_offset` px in from its edge, fading to clear over
    # `gradient_band_height` px toward the middle; side insets narrow it (reference px)
    "gradient_band_offset": 0,
    "gradient_band_height": 150,
    "gradient_band_left": 0,
    "gradient_band_right": 0,
    "gradient_band_curve": "linear",  # how the band fades out: linear, or soft (eases out toward its end)
}

BACK_STYLES = ("solid", "gradient", "band")
GRADIENT_MODES = ("linear", "center")
BAND_CURVES = ("linear", "soft")
BAND_EDGES = ("top", "bottom")  # a card's placement says which edge its band starts at (`gradient_band_edge`); a poster's band is at the top



@dataclass
class ItemContext:
    """What the engine knows about one media-server item before asking TMDB."""

    media_type: str                 # movie | show | collection
    title: str
    year: Optional[int]
    tmdb_id: Optional[int]
    tvdb_id: Optional[int]
    imdb_id: Optional[str]
    season_number: Optional[int]    # set for season posters and episode cards (0 = Specials)
    rel_path: str                   # tracking key: "<instance>|<server item id>"
    episode_number: Optional[int] = None  # an episode's number; None for one the server gives no number
    episode_title: str = ""         # an episode's own title (`title` is its show's)
    episode: bool = False           # the item is an episode, numbered or not
    episode_tmdb_id: Optional[int] = None  # an episode's own TMDB id, from a server that gives it
    ratings: Dict[str, float] = field(default_factory=dict)  # the server's audience / critic / user ratings, 0-10
    content_rating: Optional[str] = None  # the age rating as the server shows it (R, TV-14, gb/15); seasons take the show's
    library_id: str = ""  # "<instance>:<library key>" the item was listed in; picks a per-library overlay configuration
    border: str = ""  # the holiday or border rule its poster file's border came from ("holiday:<name>" / "rule:<name>"); picks a linked overlay
    rounded_border: Tuple[int, int] = (0, 0)  # its poster file's rounded border (poster_borders.Shape); an edge band stays inside it
    has_file: bool = False  # badged on a Posterflow file of its own; False = on the image its server has
    # The media files behind the item (see media.py): a movie's versions, a show's or a season's
    # episodes, an episode's own file. None = not looked up (no active overlay needs it).
    media: Optional[List[Dict[str, Any]]] = None
    # What a custom overlay's conditions read (see rules.py). `owner_id` is the server's id of the
    # movie or show: a season and an episode are asked about through their show.
    owner_id: str = ""
    library_key: str = ""           # the item's library as the server's client takes it
    edition: str = ""               # the edition the server names (Plex)
    paths: List[str] = field(default_factory=list)  # a movie's files, a show's folder
    added_at: Optional[str] = None
    release_date: Optional[str] = None
    client: Any = field(default=None, repr=False)   # the item's media server
    lookups: Any = field(default=None, repr=False)  # the engine's rules.Lookups
    metadata: Any = field(default=None, repr=False)  # the engine's metadata.MetadataProvider

    @property
    def is_episode(self) -> bool:
        return self.episode or self.episode_number is not None

    @property
    def is_season(self) -> bool:
        return self.season_number is not None and not self.is_episode

    @property
    def canvas(self) -> str:
        return CANVAS_CARD if self.is_episode else CANVAS_POSTER

    @property
    def by_episodes(self) -> bool:
        """Is the item judged by the episodes under it (a show, a season)? A movie and an
        episode are judged by their own files."""
        return self.media_type != MEDIA_MOVIE and not self.is_episode

    @property
    def target(self) -> str:
        if self.media_type == MEDIA_MOVIE:
            return TARGET_MOVIE
        if self.media_type == MEDIA_COLLECTION:
            return TARGET_COLLECTION
        if self.is_episode:
            return TARGET_EPISODE
        return TARGET_SEASON if self.is_season else TARGET_SHOW

    @classmethod
    def from_server_item(cls, item: Any, instance_name: str, parent: Any = None) -> "ItemContext":
        """Context for a media-server item (MediaServerItem). Seasons and episodes take their
        ids, title and year from the parent show; an episode keeps its own ratings and dates.
        The kind comes from the server, so it is never guessed."""
        child = item.item_type in SHOW_PART_TYPES
        episode = item.item_type == "episode"
        ids_source = parent if (parent is not None and child) else item
        provider = {str(k).lower(): str(v) for k, v in (ids_source.provider_ids or {}).items() if v}

        def as_int(value: Optional[str]) -> Optional[int]:
            try:
                return int(str(value).strip()) if value not in (None, "") else None
            except ValueError:
                return None

        media_type = MEDIA_MOVIE if item.item_type == "movie" else MEDIA_COLLECTION if item.item_type == "collection" else MEDIA_SHOW
        title = ids_source.title if child else item.title
        if episode and parent is None:
            title = str(getattr(item, "parent_title", None) or item.title)
        facts = item if episode else ids_source  # whose ratings, age rating and dates the item goes by
        season_number = getattr(item, "season_index", None) if episode else item.index if item.item_type == "season" else None
        # Items carry "<server>:/library/sections/N" (Plex) or "<server>:<guid>" (Jellyfin); the
        # config keeps "<instance>:N" / "<instance>:<guid>", so only the last segment is kept.
        lib_raw = str(getattr(item, "library_key", "") or "") or (str(getattr(parent, "library_key", "") or "") if parent is not None else "")
        lib_key = lib_raw.split(":", 1)[-1].rsplit("/", 1)[-1] if lib_raw else ""
        year = ids_source.year if child else item.year
        return cls(
            media_type=media_type,
            title=str(title or ""),
            year=int(year) if isinstance(year, int) or (isinstance(year, str) and year.isdigit()) else None,
            tmdb_id=as_int(provider.get("tmdb")),
            tvdb_id=as_int(provider.get("tvdb")),
            imdb_id=provider.get("imdb") or None,
            season_number=int(season_number) if season_number is not None else None,
            rel_path=f"{instance_name}|{item.item_id}",
            episode_number=int(item.index) if episode and item.index is not None else None,
            episode_title=str(item.title or "") if episode else "",
            episode=episode,
            # With no parent the ids above are the episode's own, so nothing tells the two apart.
            episode_tmdb_id=as_int({str(k).lower(): v for k, v in (item.provider_ids or {}).items()}.get("tmdb")) if episode and parent is not None else None,
            ratings=dict(getattr(facts, "ratings", None) or {}),
            content_rating=str(getattr(facts, "content_rating", None) or getattr(ids_source, "content_rating", None) or "").strip() or None,
            library_id=f"{instance_name}:{lib_key}" if lib_key else "",
            owner_id=str(getattr(ids_source, "item_id", "") or ""),
            library_key=lib_key,
            edition=str(getattr(ids_source, "edition_title", None) or ""),
            paths=[str(p) for p in (getattr(facts, "paths", None) or [])],
            added_at=getattr(facts, "added_at", None),
            release_date=getattr(facts, "release_date", None),
            client=getattr(item, "client", None),
        )


LINE_BREAK_MARK = " ⏎ "  # a badge's line break as its signature writes it: an item's signature keeps one badge per line
TEXT_GAP = "\x1f"  # in a badge's text: a space the badge's `gap` widens or narrows
TEXT_GAP_BREAK = "\x0b"  # in a badge's text: a line break the badge's `gap` widens or narrows
# In a badge's text: the part between TEXT_FIT and TEXT_FIT_END gets smaller, on its own, when the
# badge would come closer than SIDE_MARGIN reference px to the image's sides. TEXT_FIT_ALT opens
# a second such part (a name in another language), which may be sized apart: see OverlayBadge.sizes.
TEXT_FIT = "\x0e"
TEXT_FIT_ALT = "\x10"
TEXT_FIT_END = "\x0f"
SIDE_MARGIN = 35


# A language's face of the bundled Chinese, Japanese and Korean font, by the language code's first part or its region
_CJK_FACES = {"ja": "jp", "ko": "kr", "zh": "sc", "cn": "hk", "yue": "hk"}
_CJK_REGIONS = {"tw": "tc", "hant": "tc", "hk": "hk", "mo": "hk", "cn": "sc", "sg": "sc", "hans": "sc"}


def cjk_face(language: Any) -> str:
    """The face that writes a language's characters: jp, kr, sc (Simplified Chinese), tc
    (Traditional) or hk. '' for any other language (en-US) and for none."""
    first, *rest = str(language or "").lower().replace("_", "-").split("-")
    face = _CJK_FACES.get(first, "")
    return next((_CJK_REGIONS[part] for part in rest if part in _CJK_REGIONS), face) if first == "zh" else face


def is_wide(ch: str) -> bool:
    """Is the character a full-width one (Japanese, Chinese, Korean)? It takes the room of two letters."""
    return unicodedata.east_asian_width(ch) in ("W", "F")


@dataclass
class OverlayBadge:
    """One resolved overlay: the text to draw plus optional per-badge color overrides. A line
    break in `text` stacks its lines. `key` names the state (e.g. "airing") and `signature`
    must change whenever the rendered output would — it decides when a badge is re-composed
    and re-uploaded."""

    key: str
    text: str
    back_color: Optional[str] = None
    font_color: Optional[str] = None
    placement_overrides: Dict[str, Any] = field(default_factory=dict)
    image: Optional[str] = None  # a PNG drawn instead of text (absolute path); `text` then only labels it in logs
    image_width: int = 0         # width the image is scaled to, reference px; 0 = its own size
    image_height: int = 0        # height it is scaled to instead (the width follows): lettering of one height, any width
    # More PNGs drawn to the right of `image` on the same line, as (path, height) pairs: each
    # at its own height, centered on the line, `image_gap` reference px apart.
    image_tail: tuple = ()
    image_gap: int = 0
    # Sharing a line (see render.join_lines): `line` on a badge lets another type's badge be
    # drawn at its end, {height, gap, dot: (path, height) or None}; `joins` names the type whose
    # line this badge joins when that type draws one on the same poster.
    line: Optional[Dict[str, Any]] = None
    joins: str = ""
    fit: bool = False  # scaled down, for this poster only, when wider than the room its offset leaves
    # Outline drawn around the image's shape before it is placed: {width (image px), color
    # '#RRGGBB', opacity 0-100, soft (edge blur, image px)}; None = the image as it is.
    image_effect: Optional[Dict[str, Any]] = None
    image_stamp: str = ""  # identifies the image's content (a short hash), so a replaced file re-badges
    # The badge's own box, drawn around the text INSIDE the placement's backdrop (which then wraps
    # it as a separate layer): {fill '#RRGGBBAA', line_width, line_color, padding, radius,
    # min_width, max_width} in reference px. None = the backdrop is the only box.
    box: Optional[Dict[str, Any]] = None
    # Of the badges of one type that share a group only the heaviest is drawn (the first on a tie).
    group: str = ""
    weight: int = 0
    # Reference px added at each TEXT_GAP of a line and each TEXT_GAP_BREAK between lines; negative brings them closer.
    gap: float = 0
    # Reference px the server's view of the image cuts off each side: the badge is kept SIDE_MARGIN inside what is left.
    side_crop: int = 0
    # Text size, in reference px, of the TEXT_FIT parts and of the TEXT_FIT_ALT parts; 0 or missing = the placement's size.
    sizes: tuple = ()
    # Chinese, Japanese and Korean share characters each writes its own way: the face (see cjk_face)
    # that draws them in the badge's text, and the one for its TEXT_FIT_ALT parts. '' or missing = not known.
    cjk: tuple = ()
    # A badge of several boxes, stacked or side by side, each an image with a text beside it (a
    # flag and its language code): ((image path or "", text), ...). `text` then only labels the
    # badge in logs. `cell_style` is {image_height, gap (image to text), spacing (box to box),
    # across (side by side), image_side ("left" | "right")}, in reference px.
    cells: tuple = ()
    cell_style: Optional[Dict[str, Any]] = None

    @property
    def plain_text(self) -> str:
        """The text on one line, as logs, the preview's label and the signature write it."""
        text = self.text.replace(TEXT_GAP, " ").replace(TEXT_FIT, "").replace(TEXT_FIT_ALT, "").replace(TEXT_FIT_END, "")
        return LINE_BREAK_MARK.join(text.splitlines())

    @property
    def signature(self) -> str:
        sig = f"{self.key}|{self.plain_text}|{self.back_color or ''}|{self.font_color or ''}"
        if self.gap:
            sig += f"|gap={self.gap:g}"
        if TEXT_FIT in self.text or TEXT_FIT_ALT in self.text:
            sig += f"|fit={SIDE_MARGIN}"
        if any(self.sizes):
            sig += "|sizes=" + ",".join(f"{size:g}" for size in self.sizes)
        if self.side_crop:
            sig += f"|crop={self.side_crop}"
        if self.box:
            sig += "|box=" + ",".join(f"{k}={self.box[k]}" for k in sorted(self.box))
        if self.image:
            names = "+".join(os.path.basename(path) for path in (self.image, *(path for path, _h in self.image_tail)))
            sig += f"|{names}{'@' + self.image_stamp if self.image_stamp else ''}|{self.image_width}"
            if self.image_height:
                sig += "|h=" + "+".join(str(h) for h in (self.image_height, *(h for _p, h in self.image_tail)))
            if self.image_gap:
                sig += f"|g={self.image_gap}"
            if self.image_effect:
                sig += "|" + ",".join(f"{k}={self.image_effect[k]}" for k in sorted(self.image_effect))
        if self.joins:
            sig += f"|join={self.joins}"
        if self.cells:
            style = self.cell_style or {}
            sig += "|cells=" + "+".join(f"{os.path.basename(path)}:{text}" for path, text in self.cells)
            sig += f"{'@' + self.image_stamp if self.image_stamp else ''}|" + ",".join(f"{k}={style[k]}" for k in sorted(style))
        return sig


class OverlayType:
    """Base class for an overlay sub-module. Subclass it in services/overlays/types/<key>.py
    and set the class attributes; the registry discovers it automatically."""

    key: str = ""
    label: str = ""
    description: str = ""
    order: int = 100
    # What this overlay can decorate: poster kinds (TARGET_MOVIE / TARGET_SHOW / TARGET_SEASON)
    # and TARGET_EPISODE for episode cards. An overlay of the type badges posters or cards (its canvas).
    targets: tuple = (TARGET_MOVIE, TARGET_SHOW)
    # What this overlay needs the engine to fetch: "tmdb" (and "providers" for the watch
    # providers, "keywords" for a movie's keywords), "media" (the item's media files:
    # resolution, HDR, audio). Override needs_for() when that depends on the options (e.g.
    # a rating source the user picks).
    needs: tuple = ()
    # Shared placement fields the page hides because the type sets them per state
    # (e.g. a status overlay colors every badge itself, so a shared back_color is noise).
    # "text" / "backdrop" hide those whole panels (an image badge has no text to style).
    hidden_placement: tuple = ()
    # {panel or key: {option: value or values}}: hidden the same way, but only while the options
    # hold those values (a type that draws text in one style and images in the others).
    hidden_placement_when: Dict[str, Dict[str, Any]] = {}
    # {when: {option: value or values}, note}: while the options hold those values another overlay
    # places the badge, so the page greys out the Position and Backdrop cards and shows the note.
    placement_lock: Dict[str, Any] = {}
    # Types that draw PNG badges: their files (an images.ImageLibrary) and, from image_items(),
    # the keys a user may replace with an upload, each with its label.
    images: Any = None
    # Every overlay of the type that covers an item's library draws its own badge, each named
    # after its overlay. Otherwise an item takes one overlay of the type.
    multi: bool = False
    # {"group": option key, "weight": option key} of a type whose overlays can share a group: the
    # page shows the weight on the tab of an overlay that is in one.
    group_options: Dict[str, str] = {}

    def default_placement(self) -> Dict[str, Any]:
        return dict(DEFAULT_PLACEMENT)

    def card_placement(self) -> Dict[str, Any]:
        """Where a new card overlay of the type starts, in card space."""
        return self.default_placement()

    def placement_for(self, canvas: str) -> Dict[str, Any]:
        return self.card_placement() if canvas == CANVAS_CARD else self.default_placement()

    def canvases(self) -> tuple:
        """What an overlay of the type can badge: posters, cards or either."""
        return tuple(c for c, on in ((CANVAS_POSTER, any(t in POSTER_TARGETS for t in self.targets)), (CANVAS_CARD, TARGET_EPISODE in self.targets)) if on)

    def default_options(self) -> Dict[str, Any]:
        return {}

    def schema(self) -> List[Dict[str, Any]]:
        """Field descriptors the Overlays page renders for `options` (see OptionFields.tsx). A
        field marked `canvas` is shown for overlays of that canvas only."""
        return []

    def schema_for(self, canvas: str) -> List[Dict[str, Any]]:
        """The fields of an overlay of one canvas. A card overlay's help names the card's space."""
        other = CANVAS_POSTER if canvas == CANVAS_CARD else CANVAS_CARD
        fields = [f for f in self.schema() if f.get("canvas") != other]
        return _in_card_space(fields) if canvas == CANVAS_CARD else fields

    def needs_for(self, options: Dict[str, Any]) -> tuple:
        return self.needs

    def card_needs(self, options: Dict[str, Any]) -> tuple:
        """What a card overlay with these options needs the engine to fetch."""
        return self.needs_for(options)

    def image_items(self) -> List[tuple]:
        """(key, label) of every image file of this type (see `images`)."""
        return []

    def image_items_in(self, image_set: str) -> List[tuple]:
        """The files of one set, for a type whose sets do not all hold the same ones."""
        return self.image_items()

    def image_source(self, key: str, image_set: str) -> str:
        """Where a badge's file in a set comes from (see ImageLibrary.source). A type that joins
        some badges from parts answers for those itself."""
        library = getattr(self, "images", None)
        return library.source(key, image_set) if library is not None else "none"

    def image_png(self, key: str, image_set: str) -> Optional[bytes]:
        """A badge the set has no file for, drawn by the type itself as PNG bytes, or None."""
        return None

    def normalize_options(self, raw: Any) -> Dict[str, Any]:
        """Coerce a stored/user options dict into a valid one (defaults fill gaps)."""
        defaults = self.default_options()
        if not isinstance(raw, dict):
            return defaults
        merged = dict(defaults)
        merged.update({k: v for k, v in raw.items() if k in defaults})
        return merged

    def variants(self, options: Dict[str, Any]) -> List[Dict[str, Any]]:
        """Sample states for the preview page: [{key, label}]. A variant that stands for a row of
        a states table carries `group` (the table's option key) and `item` (the row's key): the
        page then shows it only while that row is on, in the row's priority order where rows
        have one, from the options being edited rather than these defaults."""
        return []

    def resolve_variant(self, variant: str, options: Dict[str, Any]) -> Optional[OverlayBadge]:
        """The badge a preview variant draws."""
        return None

    def preview_badge(self, variant: str, options: Dict[str, Any], canvas: str = CANVAS_POSTER) -> Optional[OverlayBadge]:
        """The badge a preview variant draws on a poster or on an episode card."""
        return self.resolve_variant(variant, options)

    def resolve(self, ctx: ItemContext, options: Dict[str, Any], meta: Dict[str, Any]) -> Optional[OverlayBadge]:
        """The badge for a real item, or None to draw nothing. `meta` is the engine-fetched
        metadata for the item (may be empty when a source is unavailable)."""
        return None

    def describe(self) -> Dict[str, Any]:
        opts = self.default_options()
        canvases = self.canvases()
        cards = CANVAS_CARD in canvases
        return {
            "canvases": list(canvases),
            "card_schema": self.schema_for(CANVAS_CARD) if cards else None,
            "card_placement": self.card_placement() if cards else None,
            "key": self.key,
            "label": self.label,
            "description": self.description,
            "order": self.order,
            "targets": list(self.targets),
            "needs": list(self.needs),
            "hidden_placement": list(self.hidden_placement),
            "hidden_placement_when": self.hidden_placement_when or None,
            "placement_lock": self.placement_lock or None,
            "multi": self.multi,
            "group_options": self.group_options or None,
            "schema": self.schema_for(CANVAS_POSTER),
            "variants": self.variants(opts),
            "default_placement": self.default_placement(),
            "default_options": opts,
        }


def _in_card_space(value: Any) -> Any:
    """A schema with every help text that names the poster's space naming the card's instead."""
    if isinstance(value, str):
        return value.replace(POSTER_SPACE, CARD_SPACE)
    if isinstance(value, list):
        return [_in_card_space(v) for v in value]
    if isinstance(value, dict):
        return {k: _in_card_space(v) for k, v in value.items()}
    return value


def normalize_placement(raw: Any, defaults: Optional[Dict[str, Any]] = None, canvas: str = CANVAS_POSTER) -> Dict[str, Any]:
    """Coerce a placement dict into valid values, filling gaps from `defaults`. What is measured
    across the canvas may reach as far as the canvas is wide."""
    across = 2000 if canvas == CANVAS_CARD else 1000
    base = dict(defaults or DEFAULT_PLACEMENT)
    if not isinstance(raw, dict):
        return base
    out = dict(base)

    def _int(key: str, lo: int, hi: int) -> None:
        try:
            out[key] = max(lo, min(hi, int(raw.get(key, base[key]))))
        except (TypeError, ValueError):
            out[key] = base[key]

    def _color(key: str) -> None:
        val = str(raw.get(key, base[key]) or "").strip()
        out[key] = val if re.fullmatch(r"#(?:[0-9a-fA-F]{6}|[0-9a-fA-F]{8})", val) else base[key]

    ha = str(raw.get("horizontal_align", base["horizontal_align"])).lower()
    out["horizontal_align"] = ha if ha in H_ALIGNS else base["horizontal_align"]
    va = str(raw.get("vertical_align", base["vertical_align"])).lower()
    out["vertical_align"] = va if va in V_ALIGNS else base["vertical_align"]
    _int("horizontal_offset", -across, across)
    _int("vertical_offset", -1500, 1500)
    _int("font_size", 8, 400)
    _int("letter_spacing", 0, 100)
    _int("stroke_width", 0, 20)
    _int("back_padding", 0, 200)
    _int("back_min_width", 0, across)
    _int("back_max_width", 0, across)
    if out["back_max_width"] and out["back_max_width"] < out["back_min_width"]:
        out["back_max_width"] = out["back_min_width"]  # a ceiling below the floor is the floor
    _int("back_radius", 0, 500)
    _int("back_line_width", 0, 50)
    _int("gradient_angle", 0, 359)
    _int("gradient_spread", 0, 500)
    _int("gradient_band_offset", 0, 1400)
    _int("gradient_band_height", 20, 1500)
    _int("gradient_band_left", 0, across)
    _int("gradient_band_right", 0, across)
    for key in ("font_color", "stroke_color", "back_color", "back_line_color"):
        _color(key)
    start = str(raw.get("gradient_start", base["gradient_start"]) or "").strip()
    out["gradient_start"] = start if start == "" or re.fullmatch(r"#(?:[0-9a-fA-F]{6}|[0-9a-fA-F]{8})", start) else base["gradient_start"]
    style = str(raw.get("back_style", base["back_style"])).lower()
    out["back_style"] = style if style in BACK_STYLES else base["back_style"]
    mode = str(raw.get("gradient_mode", base["gradient_mode"])).lower()
    out["gradient_mode"] = mode if mode in GRADIENT_MODES else base["gradient_mode"]
    curve = str(raw.get("gradient_band_curve", base["gradient_band_curve"])).lower()
    out["gradient_band_curve"] = curve if curve in BAND_CURVES else base["gradient_band_curve"]
    # Only a card's band has an edge to pick. A poster's placement never carries the key, so its settings hash stays as it was.
    out.pop("gradient_band_edge", None)
    if canvas == CANVAS_CARD:
        edge = str(raw.get("gradient_band_edge", base.get("gradient_band_edge", "top"))).lower()
        out["gradient_band_edge"] = edge if edge in BAND_EDGES else "top"
    back_enabled = raw.get("back_enabled", base["back_enabled"])
    out["back_enabled"] = back_enabled if isinstance(back_enabled, bool) else str(back_enabled).lower() != "false"
    out["font"] = os.path.basename(str(raw.get("font", base["font"]) or base["font"]))
    if out["font"] in RETIRED_FONTS and _resolve_font([out["font"]]) is None:
        out["font"] = RETIRED_FONTS[out["font"]]
    out["font_weight"] = str(raw.get("font_weight", base["font_weight"]) or "").strip()[:40]
    return out
