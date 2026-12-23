"""What the overlays routes answer with: the types as the page draws them, the saved settings, and the small answers."""

from typing import Any, Dict, List, Literal

from pydantic import BaseModel, with_config
from typing_extensions import NotRequired, TypedDict

from api.settings import SavedLibraryConfig
from services.overlays.base import BACK_STYLES, BAND_CURVES, BAND_EDGES, CANVAS_CARD, CANVAS_POSTER, GRADIENT_MODES, H_ALIGNS, V_ALIGNS
from services.poster_borders import HOLIDAY, RULE
from util.api_models import AS_BUILT

# What an overlay badges: posters (measured in 1000x1500) or episode cards (1920x1080)
OverlayCanvas = Literal[CANVAS_POSTER, CANVAS_CARD]


@with_config(AS_BUILT)
class OverlayChoice(TypedDict):
    value: str
    label: str


@with_config(AS_BUILT)
class OverlayRuleField(TypedDict):
    """One thing a condition can look at, with the comparisons it offers."""

    key: str
    label: str
    group: str
    kind: Literal["tag", "text", "number", "days", "choice"]  # tag = the item carries the value or not; days = a number of days, or a date; choice = one of `options`
    ops: List[OverlayChoice]
    options: List[OverlayChoice]
    help: str
    placeholder: str
    step: int | float
    pattern: str  # what a value must look like (a regular expression); one that does not is marked
    needs: List[str]  # what the field reads that has to be fetched: "tmdb" needs the TMDB key
    suggest: Literal["", "list", "search"]  # list = the values there are, to pick from; search = looked up as the user types; "" = typed
    multi: bool  # a condition may hold several values of the field: any one of them will do
    start: int | float | str | None  # what a new condition on the field starts with, where the kind's own start would not do
    region: bool  # a condition on the field may name a region (a chart TMDB keeps per country)
    offered: bool  # false = not offered for a new condition; one saved on it is still shown, so it can be removed


@with_config(AS_BUILT)
class OverlayToggle(TypedDict):
    key: str
    label: str
    help: NotRequired[str]


@with_config(AS_BUILT)
class OverlayFieldItem(TypedDict):
    """One row of a states table, with its own fields."""

    key: str
    label: str
    fields: List["OverlayField"]
    disabled_fields: NotRequired[List[str]]  # fields that never apply to the row (drawn grayed out)


@with_config(AS_BUILT)
class OverlayField(TypedDict):
    """One option of an overlay type, as the page draws it. A field carries only the keys its kind uses."""

    # images = the uploader for a type's PNG badges; toggles = several switches in one row;
    # pair = two fields on one line; badges = a custom overlay's own list of badges
    kind: Literal["number", "toggle", "text", "color", "select", "states", "images", "toggles", "pair", "badges"]
    key: str
    label: str
    help: NotRequired[str]
    canvas: NotRequired[OverlayCanvas]  # the field belongs to one canvas: a card overlay's own version of a field
    section: NotRequired[str]  # the sub-heading the field is grouped under
    compact: NotRequired[bool]  # pair: two small number fields that share one cell
    in_text_card: NotRequired[bool | Literal["cell"]]  # drawn in the Text card while it shows: true = its top row, "cell" = beside the text color
    depends_on: NotRequired[str]  # a toggle option: the field is dimmed while that toggle is off
    show_when: NotRequired[Dict[str, str | List[str]]]  # shown only while each named option has that value, or one of those values
    disabled_when: NotRequired[Dict[str, str]]  # grayed out while every named option holds that value
    disabled_help: NotRequired[str]  # why it is grayed out
    min: NotRequired[int]
    max: NotRequired[int]
    step: NotRequired[int | float]  # a fraction = a decimal number field
    alpha: NotRequired[bool]
    optional: NotRequired[bool]
    options: NotRequired[List[OverlayChoice]]
    items: NotRequired[List[OverlayFieldItem]]  # states: one row per item, each with its own fields
    item_label: NotRequired[str]  # states: the heading of the item column
    toggles: NotRequired[List[OverlayToggle]]  # toggles: the switches of the row
    split: NotRequired[int | List[int]]  # states: this many tables side by side, or tables of these row counts
    set_option: NotRequired[str]  # images: the option that holds the image set drawn
    noun: NotRequired[str]  # images: what one file is called
    set_map: NotRequired[Dict[str, str]]  # images: the set each value of the set option draws, where a value is not a set itself
    choices: NotRequired[Dict[str, List[OverlayChoice]]]  # states: lists of choices its rows share, by name
    options_from: NotRequired[str]  # a select column: the shared list of choices it offers
    pair: NotRequired[List["OverlayField"]]  # pair: the two fields
    kind_option: NotRequired[str]  # badges: the option that says whether the badges are text or images
    text_help: NotRequired[str]  # badges: what the wording column's info icon says
    text_limit: NotRequired[int]  # badges: how long a wording may be
    fields: NotRequired[List[OverlayRuleField]]  # badges: what a condition can look at
    modes: NotRequired[List[OverlayChoice]]  # badges: the "all or any" choices


@with_config(AS_BUILT)
class OverlayVariant(TypedDict):
    """One badge a type can draw, for the preview's picker."""

    key: str
    label: str
    option: NotRequired[str]  # the label comes from this option's value (`labels`); a value with no label hides the variant
    labels: NotRequired[Dict[str, str]]
    group: NotRequired[str]  # it stands for a row of a states table: the table's option
    item: NotRequired[str]  # and the row: shown only while that row is on
    server: NotRequired[str]  # shown only while the overlay covers a media server of this kind


@with_config(AS_BUILT)
class OverlayPlacement(TypedDict):
    """Where a badge sits and how its text and backdrop are drawn, in px of its canvas."""

    horizontal_align: Literal[*H_ALIGNS]
    horizontal_offset: int
    vertical_align: Literal[*V_ALIGNS]
    vertical_offset: int
    font: str
    font_weight: str
    font_size: int
    font_color: str
    letter_spacing: int
    stroke_width: int
    stroke_color: str
    back_enabled: bool  # false = text only: nothing behind the text
    back_style: Literal[*BACK_STYLES]  # solid = flat box; gradient = the box takes a gradient; band = full-width fade from an edge, no box
    back_color: str
    back_padding: int
    back_min_width: int  # the box is at least this wide; 0 = fit the text
    back_max_width: int  # and at most this wide: overflowing text is shrunk for that badge only; 0 = no limit
    back_radius: int
    back_line_color: str
    back_line_width: int
    gradient_start: str  # gradient and band styles fade this color to transparent; "" = the badge's backdrop color
    gradient_mode: Literal[*GRADIENT_MODES]  # gradient box: along the angle, or a solid middle fading out to the box edges
    gradient_angle: int  # linear: CSS-style degrees (0 = to top, 90 = to right)
    gradient_spread: int  # center: how far the glow reaches past the box
    gradient_band_offset: int  # band: solid this far in from its edge
    gradient_band_height: int  # band: fading to clear over this height
    gradient_band_left: int  # band: side insets narrow it
    gradient_band_right: int
    gradient_band_curve: Literal[*BAND_CURVES]  # band: a straight fade, or one that eases out toward its end
    gradient_band_edge: NotRequired[Literal[*BAND_EDGES]]  # band on an episode card only: the edge it starts at. A poster's is always at the top


@with_config(AS_BUILT)
class OverlayPlacementLock(TypedDict):
    when: Dict[str, Any]
    note: str


@with_config(AS_BUILT)
class OverlayGroupOptions(TypedDict):
    group: str
    weight: str


@with_config(AS_BUILT)
class OverlayTypeInfo(TypedDict):
    """An overlay type as the page draws it."""

    canvases: List[OverlayCanvas]  # what an overlay of the type can badge
    card_schema: List[OverlayField] | None  # a card overlay's fields
    card_placement: OverlayPlacement | None  # and its starting placement
    key: str
    label: str
    description: str
    order: int
    targets: List[str]
    needs: List[str]
    hidden_placement: List[str]  # placement fields the type sets per state, so the page hides them; "text" and "backdrop" hide those whole panels
    hidden_placement_when: Dict[str, Dict[str, Any]] | None  # hidden the same way, but only while the options hold the named values
    placement_lock: OverlayPlacementLock | None  # while the options hold these values another overlay places the badge: the page shows the note
    multi: bool  # every overlay of the type that covers a library draws its own badge there
    group_options: OverlayGroupOptions | None  # the options holding an overlay's group and its weight in it
    schema: List[OverlayField]
    variants: List[OverlayVariant]
    default_placement: OverlayPlacement
    default_options: Dict[str, Any]


class OverlayTypes(BaseModel):
    types: List[OverlayTypeInfo]


@with_config(AS_BUILT)
class OverlayDefinition(TypedDict):
    """One named overlay of a type, with its own placement and options: for every selected library, or for the libraries it names."""

    name: str
    enabled: bool  # off = as if it did not exist: its libraries fall back to an all-libraries overlay
    all_libraries: bool
    libraries: List[str]  # "instance:key" each
    borders: List[str]  # linked to these holidays and border rules, it is used only on posters with their border
    canvas: OverlayCanvas
    keep_in_crop: NotRequired[bool]  # a card overlay: its badges are moved inside what a server's cropped view of a card shows
    placement: OverlayPlacement
    options: Dict[str, Any]


@with_config(AS_BUILT)
class OverlayTypeConfig(TypedDict):
    enabled: bool
    overlays: List[OverlayDefinition]


@with_config(AS_BUILT)
class OverlaysConfig(TypedDict):
    """The saved overlay settings."""

    enabled: bool
    all_libraries: bool  # every enabled movie and show library, the ones enabled later too; else only the ones in `libraries`
    libraries: List[str]  # "instance:key" each
    badge_server_posters: bool  # also badge items Posterflow has no poster file for, on the media server's own poster
    badge_server_cards: bool  # the same for episode cards
    badge_video_frames: bool  # with that on: also badge an episode whose only card is a frame its server cut from the video
    prune_plex_uploads: bool  # after a badge goes up, remove the superseded uploads from the item's Plex bundle
    types: Dict[str, OverlayTypeConfig]


class OverlayBorderChoice(BaseModel):
    """A holiday or a border rule of the Border Replacer that an overlay can be linked to."""

    key: str
    kind: Literal[HOLIDAY, RULE]
    name: str
    detail: str  # the holiday's dates, or what the rule matches


class OverlaysSettings(BaseModel):
    config: OverlaysConfig
    has_tmdb_key: bool
    library_configs: List[SavedLibraryConfig]  # the enabled movie and show libraries of each media server
    badged_count: int  # items carrying a badge on a server
    borders: List[OverlayBorderChoice]
    server_types: Dict[str, str]  # each media server's kind, by instance name


class OverlaysConfigSaved(BaseModel):
    success: Literal[True]
    config: OverlaysConfig
    badged_count: int


@with_config(AS_BUILT)
class OverlayRuleValue(TypedDict):
    value: str
    label: str  # its name as the list shows it
    note: NotRequired[str]  # what the list shows beside the name: the server or instance it is on, a label's count, a language's code
    instance: NotRequired[str]  # the Arr instance or the media server the value is one of


class OverlayRuleValues(BaseModel):
    field: str
    values: List[OverlayRuleValue]
    unreachable: List[str]  # the sources that did not answer


class OverlayFont(BaseModel):
    id: str
    label: str
    source: Literal["config", "bundled"]
    weights: List[str]  # the named weights of a variable font; none for a static font


class OverlayFonts(BaseModel):
    fonts: List[OverlayFont]


class OverlayExportOptions(BaseModel):
    images: Dict[str, int]  # per type, how many of its images the user replaced


class OverlayImage(BaseModel):
    key: str
    label: str
    source: Literal["custom", "bundled", "fallback", "none"]  # fallback = the set has no file for it, the default set's is drawn
    custom: bool


class OverlayImageList(BaseModel):
    type: str
    set: str
    set_label: str
    fallback_label: str  # the label of the type's default set, whose file stands in where this set has none
    noun: str
    folder: str
    images: List[OverlayImage]


class OverlayImageRemoved(BaseModel):
    success: Literal[True]
    type: str
    key: str
    set: str
    custom: Literal[False]


class OverlayImageStored(BaseModel):
    success: Literal[True]
    type: str
    key: str
    set: str
    custom: Literal[True]
    width: int  # the size of the image sent, before it is fitted onto the type's frame
    height: int


class CustomBadgeStored(BaseModel):
    """A custom overlay's picture, kept under a new id."""

    success: Literal[True]
    id: str
    width: int  # as kept: trimmed to what is drawn
    height: int


@with_config(AS_BUILT)
class OverlayImportItem(TypedDict):
    """One overlay a shared file holds."""

    index: int  # its place in the file
    type: str
    type_label: str
    name: str
    badges: int | None  # a custom overlay's badges; none for the other types
    images: int
    missing_images: int
    notes: List[str]


@with_config(AS_BUILT)
class OverlayImportImages(TypedDict):
    """A built-in type's replaced images that a shared file carries."""

    type: str
    label: str
    noun: str
    count: int
    replaces: int  # how many of them the user also replaced here


class OverlayImportContents(BaseModel):
    file: str
    overlays: List[OverlayImportItem]
    images: List[OverlayImportImages]
    unknown: int  # overlays this version cannot read: of a type it does not have


@with_config(AS_BUILT)
class ImportedOverlay(TypedDict):
    type: str
    overlay: OverlayDefinition  # switched off, for the page to add and save


class OverlaysImported(BaseModel):
    success: Literal[True]
    overlays: List[ImportedOverlay]
    images: Dict[str, int]  # per type, how many of its images were stored


class OverlaysRunQueued(BaseModel):
    success: Literal[True]
    job_id: int
    message: str
