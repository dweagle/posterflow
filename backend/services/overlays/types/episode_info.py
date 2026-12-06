"""Episode info: the episode's number as text on its card (S02E05), Kometa's episode_info
overlay, with its air date and its name when asked. The date goes beside the number or stands
in for it; the name goes on the same line or on a line of its own, and a long name goes over
two rows. The name can come in a second language too, the show's original one or one you pick,
as TMDB has it: under the name, over it, or in its place. The name and the second one can each
have a text size of their own. The badge is picked from choices: how the number and the date
are written, where the names go, what stands between them. Custom wording swaps the choices
for a line of your own, with the variables of a custom badge (text_vars.py). Episodes with a
Posterflow card can be left out: a card made with its number on it needs no badge for it.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import replace
from datetime import date
from typing import Any, Callable, Dict, List, Optional, Tuple

from .. import text_vars
from ..base import (
    DEFAULT_PLACEMENT, ItemContext, OverlayBadge, OverlayType, TARGET_EPISODE, TEXT_FIT, TEXT_FIT_ALT, TEXT_FIT_END, TEXT_GAP, TEXT_GAP_BREAK,
    cjk_face, is_wide,
)
from ..rules import Unavailable

DEFAULT_TEXT = "S<<season_number0>>E<<episode_number0>>"
TEXT_LIMIT = 120
NAME_LIMIT_MAX = 120
NAME_GAP_RANGE = (-100, 300)
SIZE_MAX = 400

# How the number is written: choice → its wording.
NUMBER_STYLES = {
    "s00e00": "S<<season_number0>>E<<episode_number0>>",
    "s0e0": "S<<season_number>>E<<episode_number>>",
    "0x00": "<<season_number>>x<<episode_number0>>",
    "words": "Season <<season_number>> · Episode <<episode_number>>",
    "episode": "Episode <<episode_number>>",
    "e00": "E<<episode_number0>>",
    "none": "",
}
# A format may carry the air date: beside the number (choice → its number style), or by itself.
DATED = {f"{key}_date": key for key in NUMBER_STYLES if key != "none"}
DATE_ONLY = "date"
FORMATS = (*(key for key in NUMBER_STYLES if key != "none"), *DATED, DATE_ONLY, "none")
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def _in_numbers(order: str, sign: str, zeros: bool) -> Callable[[date], str]:
    """A date in numbers: `order` of y, m and d, `sign` between them, with or without leading zeros."""
    def write(d: date) -> str:
        parts = {"y": str(d.year), "m": f"{d.month:02}" if zeros else str(d.month), "d": f"{d.day:02}" if zeros else str(d.day)}
        return sign.join(parts[part] for part in order)
    return write


# How the air date is written; a choice's label is the preview's date written that way. Each
# style in numbers comes with leading zeros and, as `<key>_short`, without.
DATE_STYLES: Dict[str, Callable[[date], str]] = {
    "mdy": lambda d: f"{_MONTHS[d.month - 1]} {d.day}, {d.year}",
    "dmy": lambda d: f"{d.day} {_MONTHS[d.month - 1]} {d.year}",
    **{f"{key}{'' if zeros else '_short'}": _in_numbers(order, sign, zeros)
       for key, order, sign in (("mdy_slash", "mdy", "/"), ("dmy_slash", "dmy", "/"), ("mdy_dash", "mdy", "-"), ("dmy_dash", "dmy", "-"), ("iso", "ymd", "-"))
       for zeros in (True, False)},
}
NAME_PLACES = {"off": "Not shown", "after": "After the number", "before": "Before the number", "above": "Above the number", "below": "Below the number"}
_SAME_LINE = ["after", "before"]
SEPARATORS = {"dot": (" · ", "Dot ( · )"), "dash": (" - ", "Dash ( - )"), "colon": (": ", "Colon ( : )"), "bar": (" | ", "Bar ( | )"), "space": (" ", "Space")}
# What a server calls an episode that has no name yet.
_STAND_IN_NAME = re.compile(r"(episode\s*#?\d+(\.\d+)?|tba|tbd)", re.IGNORECASE)
# The ones of those that can be an episode's real name: some shows name theirs "Episode 5", and a few are called TBA or TBD.
_NUMBERED_NAME = re.compile(r"episode\s*\d+", re.IGNORECASE)
_UNDECIDED_NAME = re.compile(r"tba|tbd", re.IGNORECASE)
UNDECIDED_DAYS = 7  # how long after it aired an episode called TBA may still be waiting for its name

# The name in a second language: where it goes.
SECOND_PLACES = {"off": "Not shown", "below": "Below the name", "above": "Above the name", "instead": "In place of the name"}
_STACKED = ["below", "above"]
ORIGINAL = "original"  # the language the show was made in, as TMDB lists it
# A language TMDB names episodes in: its code there, its label, the preview's episode name in it. The languages most
# shows are made in come first (TMDB shows with 20 votes or more, by original language), a language's regions together.
LANGUAGES = [
    ("en", "English", "Episode Title"),
    ("ja", "Japanese", "エピソードのタイトル"),
    ("es-MX", "Spanish (Latin America)", "Título del episodio"),
    ("es-ES", "Spanish (Spain)", "Título del episodio"),
    ("ko", "Korean", "에피소드 제목"),
    ("zh-CN", "Chinese (Simplified)", "剧集标题"),
    ("zh-TW", "Chinese (Traditional)", "劇集標題"),
    ("zh-HK", "Chinese (Hong Kong)", "劇集標題"),
    ("fr", "French", "Titre de l'épisode"),
    ("tr", "Turkish", "Bölüm adı"),
    ("pt-BR", "Portuguese (Brazil)", "Título do episódio"),
    ("pt-PT", "Portuguese (Portugal)", "Título do episódio"),
    ("de", "German", "Titel der Folge"),
    ("it", "Italian", "Titolo dell'episodio"),
    ("ru", "Russian", "Название серии"),
    ("sv", "Swedish", "Avsnittets titel"),
    ("pl", "Polish", "Tytuł odcinka"),
    ("nl", "Dutch", "Titel van de aflevering"),
    ("da", "Danish", "Afsnittets titel"),
    ("no", "Norwegian", "Episodens tittel"),
    ("fi", "Finnish", "Jakson nimi"),
    ("cs", "Czech", "Název epizody"),
    ("el", "Greek", "Τίτλος επεισοδίου"),
    ("hu", "Hungarian", "Az epizód címe"),
    ("id", "Indonesian", "Judul episode"),
    ("ro", "Romanian", "Titlul episodului"),
    ("uk", "Ukrainian", "Назва серії"),
    ("vi", "Vietnamese", "Tên tập phim"),
]
_SAMPLES = {code: sample for code, _label, sample in LANGUAGES}
_ORIGINAL_SAMPLE = _SAMPLES["ja"]
# Characters a row may not start with, and ones it may not end with (a name with no spaces is broken between two characters).
_NO_ROW_START = set("、。，．・：；？！ー々ゝゞヽヾ」』）］｝〕〉》】〗〙〟’”…‥～ぁぃぅぇぉっゃゅょゎァィゥェォッャュョヮヵヶ,.!?:;)]}")
_NO_ROW_END = set("「『（［｛〔〈《【〖〘〝‘“([{")
_ROW_ENDS = set("、。，？！：；…」』）")  # a row ends well after one of these


def _flag(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    return {"true": True, "false": False}.get(str(value).strip().lower(), default)


def _format_label(choice: str) -> str:
    """A format as its picker shows it: the preview's number written that way."""
    if choice in (DATE_ONLY, "none"):
        return "Air date" if choice == DATE_ONLY else "No number"
    number = text_vars.sample(NUMBER_STYLES[DATED.get(choice, choice)], card=True)
    return f"{number} + air date" if choice in DATED else number


def _aired(ctx: ItemContext) -> Optional[date]:
    try:
        return date.fromisoformat(str(ctx.release_date or "")[:10])
    except ValueError:
        return None


def _name(ctx: ItemContext) -> str:
    """The episode's name, '' for one its server made up. "Episode 5" is made up until the
    episode has aired, "TBA" and "TBD" until UNDECIDED_DAYS after: a server that still calls
    it that by then has it as its name. "Episode #5" is nobody's name."""
    name = str(ctx.episode_title or "").strip()
    if not _STAND_IN_NAME.fullmatch(name):
        return name
    aired = _aired(ctx)
    wait = 0 if _NUMBERED_NAME.fullmatch(name) else UNDECIDED_DAYS if _UNDECIDED_NAME.fullmatch(name) else None
    return name if aired is not None and wait is not None and (date.today() - aired).days >= wait else ""


def _length(text: str) -> int:
    """How long a name is, in characters, a full-width one counting as two."""
    return sum(2 if is_wide(ch) else 1 for ch in text)


def _row_breaks(name: str) -> List[tuple]:
    """Where a name can go over two rows: (end of the first row, start of the second, cost). A
    space costs nothing. Text written without spaces breaks between two full-width characters:
    freely after a comma or a full stop, at a small cost elsewhere, at a high one inside a
    Korean word."""
    breaks = [(i, i + 1, 0) for i, ch in enumerate(name) if ch == " "]
    for i in range(1, len(name)):
        before, after = name[i - 1], name[i]
        if " " in (before, after) or not (is_wide(before) or is_wide(after)) or after in _NO_ROW_START or before in _NO_ROW_END:
            continue
        hangul = "\uac00" <= before <= "\ud7a3" and "\uac00" <= after <= "\ud7a3"
        breaks.append((i, i, 0 if before in _ROW_ENDS else 16 if hangul else 6))
    return breaks


def _two_rows(name: str, at: int, lead: int = 0, tail: int = 0) -> List[str]:
    """A name longer than `at` characters as two rows, broken where it leaves the rows most even
    (see _row_breaks). `lead` and `tail` count what else the first and the second row carry."""
    breaks = _row_breaks(name) if at and _length(name) > at else []
    if not breaks:
        return [name]
    end, start, _cost = min(breaks, key=lambda b: max(lead + _length(name[:b[0]]), _length(name[b[1]:]) + tail) + b[2])
    return [name[:end].rstrip(), name[start:].lstrip()]


def _short(name: str, limit: int) -> str:
    """The name, cut at a word's end and closed with an ellipsis when it runs past `limit` characters."""
    if not limit or _length(name) <= limit:
        return name
    cut = name
    while _length(cut) > limit:
        cut = cut[:-1]
    if " " in cut[len(cut) // 2:]:
        cut = cut[:cut.rindex(" ")]
    return cut.rstrip(" ,;:-·") + "…"


def _same_name(one: str, other: str) -> bool:
    """Do two names read the same, whatever their capitals and punctuation?"""
    def letters(text: str) -> str:
        return "".join(ch for ch in unicodedata.normalize("NFKC", text).casefold() if ch.isalnum())
    return letters(one) == letters(other)


def _same_language(one: str, other: str) -> bool:
    """Are two language codes (en, en-US, zh-TW) the same language? Two regions of one are not."""
    (lang, _, region), (lang2, _, region2) = str(one).lower().partition("-"), str(other).lower().partition("-")
    return bool(lang) and lang == lang2 and (not region or not region2 or region == region2)


def _drawable(name: str) -> str:
    """The name as the renderer can write it, or '': it draws character by character, left to
    right, so Arabic, Hebrew, Thai and Indian scripts would come out wrong. A full-width space
    becomes a plain one."""
    name = " ".join(unicodedata.normalize("NFC", name).split())
    if any(unicodedata.bidirectional(ch) in ("R", "AL", "AN") or unicodedata.category(ch) in ("Mn", "Mc", "Me") for ch in name):
        return ""
    return name


def original_languages(language: str, countries: List[str]) -> List[str]:
    """The TMDB languages to ask for a show's original episode names, the likeliest first.
    Chinese, Portuguese and Spanish names are kept per region there, so the show's countries pick it."""
    language = str(language or "").lower()
    if language in ("zh", "cn"):  # cn is TMDB's code for Cantonese
        first = "zh-TW" if "TW" in countries else "zh-HK" if "HK" in countries or language == "cn" else "zh-CN"
        return [first, *(code for code in ("zh-CN", "zh-TW", "zh-HK") if code != first)]
    if language == "pt":
        return ["pt-BR", "pt-PT"] if "BR" in countries else ["pt-PT", "pt-BR"]
    if language == "es":
        return ["es-ES", "es-MX"] if "ES" in countries or not countries else ["es-MX", "es-ES"]
    return [language] if language else []


class EpisodeInfoOverlay(OverlayType):
    key = "episode_info"
    label = "Episode Info"
    description = "The season and episode number on each episode card, with the air date and the episode's name if you want them. The name can come in a second language too."
    order = 80
    targets = (TARGET_EPISODE,)

    def default_placement(self) -> Dict[str, Any]:
        return {
            **DEFAULT_PLACEMENT,
            "horizontal_align": "right",
            "horizontal_offset": 35,
            "vertical_align": "bottom",
            "vertical_offset": 35,
            "font_size": 55,
            "letter_spacing": 2,
            "back_color": "#00000099",
            "back_padding": 22,
            "back_radius": 30,
        }

    def default_options(self) -> Dict[str, Any]:
        return {"number": "s00e00", "date_style": "mdy", "date_separator": "dot", "name": "off", "separator": "dot", "name_gap": 0, "name_size": 0, "name_split": 30,
                "name_limit": 0, "second_name": "off", "second_language": ORIGINAL, "second_size": 0, "capitals": False, "specials": True, "own_cards": True,
                "custom": False, "text": DEFAULT_TEXT}

    def schema(self) -> List[Dict[str, Any]]:
        # Three boxes on one row: the number, the name, the second language. Which episodes get the badge has a box of its own after them.
        own = {"disabled_when": {"custom": "true"}, "disabled_help": "Custom wording is on"}
        shown = [key for key in NAME_PLACES if key != "off"]
        numbered = [key for key in FORMATS if key != "none"]
        sample_day = text_vars.CARD_SAMPLE["originally_available"]
        spacing = {"kind": "number", "key": "name_gap", "label": "Spacing", "min": NAME_GAP_RANGE[0], "max": NAME_GAP_RANGE[1], **own,
                   "help": "Moves the number and the name further apart, in px of a 1920×1080 card. A negative number brings them closer."}
        size = {"kind": "number", "key": "name_size", "label": "Size", "min": 0, "max": SIZE_MAX, **own,
                "help": "The name's own text size, in px of a 1920×1080 card. 0 gives it the number's size, the one the Text box sets."}
        return [
            {"kind": "select", "key": "number", "label": "Format", "section": "Episode number", "show_when": {"custom": "false"},
             "options": [{"value": key, "label": _format_label(key)} for key in FORMATS],
             "help": "How the season and episode number is written, with the air date beside it or in its place if you want. "
                     "The choices show season 2, episode 5."},
            {"kind": "text", "key": "text", "label": "Wording", "section": "Episode number", "show_when": {"custom": "true"},
             "help": "Your own badge text. <<season_number>> and <<episode_number>> are the numbers. Add 0 for two digits, like <<episode_number0>>. "
                     "<<title>> is the episode's name. An episode missing one of them gets no badge."},
            {"kind": "toggle", "key": "custom", "label": "Custom wording", "section": "Episode number",
             "help": "Type the badge text yourself instead of picking it here."},
            {"kind": "select", "key": "date_style", "label": "Date style", "section": "Episode number", "show_when": {"custom": "false", "number": [*DATED, DATE_ONLY]},
             "options": [{"value": key, "label": write(sample_day)} for key, write in DATE_STYLES.items()],
             "help": "How the air date is written. An episode with no air date on the server gets its number alone."},
            {"kind": "select", "key": "date_separator", "label": "Between them", "section": "Episode number", "show_when": {"custom": "false", "number": list(DATED)},
             "options": [{"value": key, "label": label} for key, (_sign, label) in SEPARATORS.items()],
             "help": "What stands between the number and the air date."},
            {"kind": "toggle", "key": "capitals", "label": "All capitals", "section": "Episode number", "in_text_card": "cell",
             "help": "Writes the whole badge in capitals: the number, the air date and the name."},
            {"kind": "select", "key": "name", "label": "Position", "section": "Episode name", **own,
             "options": [{"value": key, "label": label} for key, label in NAME_PLACES.items()],
             "help": "Where the episode's name goes: on the number's line, or on a line of its own above or below it. "
                     "A name the server made up is left out: Episode 5 until the episode has aired, TBA or TBD until 7 days after. "
                     "Past that, it is taken as the episode's real name. "
                     "A name too wide for the card gets smaller so the badge stays 35 px in from the sides. "
                     "On Jellyfin it stays 35 px inside the dotted lines."},
            {"kind": "select", "key": "separator", "label": "Between them", "section": "Episode name", **own,
             "show_when": {"name": _SAME_LINE, "number": numbered},
             "options": [{"value": key, "label": label} for key, (_sign, label) in SEPARATORS.items()],
             "help": "What stands between the number and the name."},
            {"kind": "pair", "key": "name_look", "label": "Spacing and size", "section": "Episode name", "compact": True,
             "show_when": {"name": shown, "number": numbered}, "pair": [spacing, size]},
            {**size, "section": "Episode name", "show_when": {"name": shown, "number": ["none"]}},
            {"kind": "pair", "key": "name_length", "label": "Long names", "section": "Episode name", "compact": True, "show_when": {"name": shown}, "pair": [
                {"kind": "number", "key": "name_split", "label": "Split at", "min": 0, "max": NAME_LIMIT_MAX, **own,
                 "help": "A name longer than this many characters goes over two rows. 0 never splits a name. "
                         "A Japanese, Korean or Chinese character counts as two."},
                {"kind": "number", "key": "name_limit", "label": "Cut at", "min": 0, "max": NAME_LIMIT_MAX, **own,
                 "help": "A name longer than this many characters is cut short. 0 keeps every name whole. "
                         "A Japanese, Korean or Chinese character counts as two."},
            ]},
            {"kind": "select", "key": "second_name", "label": "Position", "section": "Second language", **own,
             "options": [{"value": key, "label": label} for key, label in SECOND_PLACES.items()],
             "help": "Writes the episode's name in a second language, as TMDB has it: on a line of its own under or over the name, or in its place. "
                     "It follows the name, so it needs the name shown. An episode with no name in that language keeps the name it has. "
                     "Needs a TMDB key."},
            {"kind": "select", "key": "second_language", "label": "Language", "section": "Second language", "show_when": {"second_name": [*_STACKED, "instead"]}, **own,
             "options": [{"value": ORIGINAL, "label": "Original language"}, *({"value": code, "label": label} for code, label, _sample in LANGUAGES)],
             "help": "Original language is the one each show was made in: Japanese for an anime, Korean for a Korean drama. "
                     "A show already named in that language on your server gets no second name. "
                     "Arabic, Hebrew, Thai and Indian scripts are not written."},
            {"kind": "number", "key": "second_size", "label": "Size", "section": "Second language", "min": 0, "max": SIZE_MAX, "show_when": {"second_name": _STACKED}, **own,
             "help": "The second name's own text size, in px of a 1920×1080 card. 0 gives it the name's size."},
            {"kind": "toggle", "key": "specials", "label": "Specials too", "section": "Episodes",
             "help": "Also badge the episodes of the Specials season (season 0)."},
            {"kind": "toggle", "key": "own_cards", "label": "Posterflow cards too", "section": "Episodes",
             "help": "Also badge the episodes that have a Posterflow card. Switch it off when your cards already carry the episode's number or name. "
                     "Other overlays still badge them."},
        ]

    def normalize_options(self, raw: Any) -> Dict[str, Any]:
        defaults = self.default_options()
        if not isinstance(raw, dict):
            return defaults

        def choice(key: str, known: Any) -> str:
            value = str(raw.get(key, defaults[key]))
            return value if value in known else defaults[key]

        def whole(key: str, low: int, high: int) -> int:
            try:
                return max(low, min(high, int(raw.get(key, defaults[key]))))
            except (TypeError, ValueError):
                return defaults[key]

        return {
            "number": choice("number", FORMATS),
            "date_style": choice("date_style", DATE_STYLES),
            "date_separator": choice("date_separator", SEPARATORS),
            "name": choice("name", NAME_PLACES),
            "separator": choice("separator", SEPARATORS),
            "name_gap": whole("name_gap", *NAME_GAP_RANGE),
            "name_size": whole("name_size", 0, SIZE_MAX),
            "name_split": whole("name_split", 0, NAME_LIMIT_MAX),
            "name_limit": whole("name_limit", 0, NAME_LIMIT_MAX),
            "second_name": choice("second_name", SECOND_PLACES),
            "second_language": choice("second_language", (ORIGINAL, *_SAMPLES)),
            "second_size": whole("second_size", 0, SIZE_MAX),
            "capitals": _flag(raw.get("capitals"), defaults["capitals"]),
            "specials": _flag(raw.get("specials"), defaults["specials"]),
            "own_cards": _flag(raw.get("own_cards"), defaults["own_cards"]),
            "custom": _flag(raw.get("custom"), defaults["custom"]),
            "text": str(raw.get("text", defaults["text"]) or "").strip()[:TEXT_LIMIT],
        }

    @staticmethod
    def _second_on(options: Dict[str, Any]) -> bool:
        """Is the name in a second language asked for? It follows the name, so only with the name shown."""
        return not options.get("custom") and options.get("name", "off") != "off" and options.get("second_name", "off") != "off"

    def needs_for(self, options: Dict[str, Any]) -> tuple:
        if options.get("custom"):
            return tuple(need for need in text_vars.needs(str(options.get("text") or "")) if need != "tmdb")  # TMDB's score is the show's
        if not self._second_on(options):
            return ()
        # TMDB names the episodes; its details say which language a show was made in.
        return ("tmdb", "details", "episode_names") if options.get("second_language") == ORIGINAL else ("tmdb", "episode_names")

    def variants(self, options: Dict[str, Any]) -> List[Dict[str, Any]]:
        return [{"key": "episode", "label": "An episode"}]

    @staticmethod
    def _number_part(options: Dict[str, Any], written: Callable[[str], str], aired: Optional[date]) -> str:
        """The badge's number as the format has it: the number, the air date, or both. `written`
        fills a number style in. With no air date the number goes alone."""
        choice = str(options.get("number"))
        number = written(NUMBER_STYLES.get(DATED.get(choice, choice), ""))
        if choice != DATE_ONLY and choice not in DATED:
            return number
        day = DATE_STYLES.get(str(options.get("date_style")), DATE_STYLES["mdy"])(aired) if aired else ""
        if not number or not day:
            return number or day
        return f"{number}{SEPARATORS.get(str(options.get('date_separator')), SEPARATORS['dot'])[0]}{day}"

    @staticmethod
    def _picked(options: Dict[str, Any], number: str, name: str, second: str = "", face: str = "") -> Optional[OverlayBadge]:
        """The badge the choices make of an episode's number, its name and its name in the second
        language (any may be empty). `face` is the second language's (see cjk_face)."""
        place = options.get("name", "off")
        limit, split_at = int(options.get("name_limit") or 0), int(options.get("name_split") or 0)
        name = "" if place == "off" else name.strip()
        second_place = options.get("second_name", "off") if place != "off" else "off"
        second = second.strip() if second_place != "off" else ""
        faces = ("", face)
        if second and (second_place == "instead" or not name):
            name, second, faces = second, "", (face, "")  # it is the name: in its place, or the only one there is
        if second and _same_name(second, name):
            second = ""
        cjk = faces if any(faces) and (second or faces[0]) else ()
        name, second = _short(name, limit), _short(second, limit)

        def fitted(rows: List[str], mark: str = TEXT_FIT) -> str:
            """A name's rows, made smaller on the card when they would run too close to its sides."""
            return mark + "\n".join(rows) + TEXT_FIT_END

        def with_second(lines: str) -> str:
            """The name's lines with the second language's over or under them."""
            if not second:
                return lines
            other = fitted(_two_rows(second, split_at), TEXT_FIT_ALT)
            return f"{other}\n{lines}" if second_place == "above" else f"{lines}\n{other}"

        # The name's own size, and the second language's (the name's unless it has one).
        name_size = int(options.get("name_size") or 0)
        sizes = (name_size, (int(options.get("second_size") or 0) or name_size) if second else 0) if name else ()
        sizes = sizes if any(sizes) else ()
        if not number or not name:
            text = number or (with_second(fitted(_two_rows(name, split_at))) if name else "")
            return OverlayBadge(key="episode", text=text, sizes=sizes, cjk=cjk) if text else None
        # The spacing goes between the number and the name: never between the rows of a split name.
        gap = int(options.get("name_gap") or 0)
        if place in ("above", "below"):
            rows, turn = with_second(fitted(_two_rows(name, split_at))), TEXT_GAP_BREAK if gap else "\n"
            return OverlayBadge(key="episode", text=f"{rows}{turn}{number}" if place == "above" else f"{number}{turn}{rows}", gap=gap, sizes=sizes, cjk=cjk)
        sign = SEPARATORS.get(str(options.get("separator")), SEPARATORS["dot"])[0]
        beside = len(number) + len(sign)  # what the number's row carries besides its part of the name
        rows = fitted(_two_rows(name, split_at, *((beside, 0) if place == "after" else (0, beside))))
        if gap:
            sign = sign.replace(" ", TEXT_GAP)  # the spaces beside the separator take the spacing
        return OverlayBadge(key="episode", text=with_second(f"{number}{sign}{rows}" if place == "after" else f"{rows}{sign}{number}"), gap=gap, sizes=sizes, cjk=cjk)

    def _second(self, ctx: ItemContext, options: Dict[str, Any], meta: Dict[str, Any]) -> Tuple[str, str]:
        """The episode's name in the second language, as TMDB has it, and that language's face
        (see cjk_face); '' when TMDB has none, or when the server already names the show in that language."""
        provider = ctx.metadata
        if provider is None or not self._second_on(options):
            return "", ""
        tmdb_id, show = meta.get("tmdb_id"), meta.get("tmdb") or {}
        if tmdb_id is None:
            if getattr(provider, "paused", False):
                raise Unavailable("TMDB did not answer")
            return "", ""
        picked = str(options.get("second_language") or ORIGINAL)
        languages = original_languages(show.get("original_language"), list(show.get("countries") or [])) if picked == ORIGINAL else [picked]
        try:
            served = str(ctx.client.library_language(ctx.library_key) or "") if ctx.client is not None else ""
        except Exception:
            served = ""
        if not languages or _same_language(languages[0], served):
            return "", ""
        # A numbered season may be another one on TMDB. Specials stay with the specials.
        seasons = sorted(int(n) for n in show.get("season_episode_counts") or {}) if ctx.season_number else []
        for language in languages:
            name = provider.episode_name(tmdb_id, ctx.season_number, ctx.episode_number, language, episode_id=ctx.episode_tmdb_id, aired=ctx.release_date, seasons=seasons)
            if name is None:
                raise Unavailable("TMDB did not answer for the episode's name")
            if name:
                return _drawable(name), cjk_face(language)
        return "", ""

    @staticmethod
    def _cased(badge: Optional[OverlayBadge], options: Dict[str, Any]) -> Optional[OverlayBadge]:
        return replace(badge, text=badge.text.upper()) if badge is not None and options.get("capitals") else badge

    @staticmethod
    def _worded(wording: str, found: Dict[str, Any]) -> str:
        """A wording of your own, filled in from `found` (text_vars.values); '' when a variable
        of its has no value. The episode's name in it gets smaller like a picked name does."""
        if "title" in found:
            found = {**found, "title": f"{TEXT_FIT}{found['title']}{TEXT_FIT_END}"}
        return str(text_vars.fill(wording, found) or "").strip()

    def resolve_variant(self, variant: str, options: Dict[str, Any]) -> Optional[OverlayBadge]:
        if options.get("custom"):
            text = self._worded(str(options.get("text") or ""), text_vars.CARD_SAMPLE)
            return self._cased(OverlayBadge(key="episode", text=text) if text else None, options)
        number = self._number_part(options, lambda style: text_vars.sample(style, card=True), text_vars.CARD_SAMPLE["originally_available"])
        picked = str(options.get("second_language"))
        second = _SAMPLES.get(picked, _ORIGINAL_SAMPLE) if self._second_on(options) else ""
        return self._cased(self._picked(options, number, str(text_vars.CARD_SAMPLE["title"]), second, cjk_face(picked if picked in _SAMPLES else "ja")), options)

    def resolve(self, ctx: ItemContext, options: Dict[str, Any], meta: Dict[str, Any]) -> Optional[OverlayBadge]:
        if not ctx.is_episode or (ctx.season_number == 0 and not options.get("specials", True)):
            return None
        if ctx.has_file and not options.get("own_cards", True):
            return None
        if options.get("custom"):
            text = self._worded(str(options.get("text") or ""), text_vars.values(ctx, meta))
            return self._cased(OverlayBadge(key="episode", text=text) if text else None, options)
        def written(style: str) -> str:
            return text_vars.render(style, ctx, meta) or ""

        number, name, choice = self._number_part(options, written, _aired(ctx)), _name(ctx), str(options.get("number"))
        if _same_name(name, written(NUMBER_STYLES.get(DATED.get(choice, choice), ""))):
            name = ""  # the number already says it: "Episode 5" is written once
        return self._cased(self._picked(options, number, name, *self._second(ctx, options, meta)), options)
