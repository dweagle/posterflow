"""Episode info: the episode's number as text on its card (S02E05), Kometa's episode_info
overlay, with its air date and its name when asked. The date goes beside the number or stands
in for it; the name goes on the same line or on a line of its own, and a long name goes over
two rows. The badge is picked from choices: how the number and the date are written, where
the name goes, what stands between them. Custom wording swaps the choices for a line of your
own, with the variables of a custom badge (text_vars.py).
"""

from __future__ import annotations

import re
from dataclasses import replace
from datetime import date
from typing import Any, Callable, Dict, List, Optional

from .. import text_vars
from ..base import DEFAULT_PLACEMENT, ItemContext, OverlayBadge, OverlayType, TARGET_EPISODE, TEXT_FIT, TEXT_FIT_END, TEXT_GAP, TEXT_GAP_BREAK

DEFAULT_TEXT = "S<<season_number0>>E<<episode_number0>>"
TEXT_LIMIT = 120
NAME_LIMIT_MAX = 120
NAME_GAP_RANGE = (-100, 300)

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


def _two_rows(name: str, at: int, lead: int = 0, tail: int = 0) -> List[str]:
    """A name longer than `at` characters as two rows, broken at the space that leaves the rows
    most even. `lead` and `tail` count what else the first and the second row carry."""
    spaces = [i for i, ch in enumerate(name) if ch == " "]
    if not at or len(name) <= at or not spaces:
        return [name]
    best = min(spaces, key=lambda i: max(lead + i, len(name) - i - 1 + tail))
    return [name[:best].rstrip(), name[best + 1:].lstrip()]


def _short(name: str, limit: int) -> str:
    """The name, cut at a word's end and closed with an ellipsis when it runs past `limit` characters."""
    if not limit or len(name) <= limit:
        return name
    cut = name[:limit]
    if " " in cut[limit // 2:]:
        cut = cut[:cut.rindex(" ")]
    return cut.rstrip(" ,;:-·") + "…"


class EpisodeInfoOverlay(OverlayType):
    key = "episode_info"
    label = "Episode Info"
    description = "The season and episode number on each episode card, with the air date and the episode's name if you want them."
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
        return {"number": "s00e00", "date_style": "mdy", "date_separator": "dot", "name": "off", "separator": "dot", "name_gap": 0, "name_split": 30,
                "name_limit": 0, "capitals": False, "specials": True, "custom": False, "text": DEFAULT_TEXT}

    def schema(self) -> List[Dict[str, Any]]:
        # Three boxes on one row: the number, the name, the specials.
        own = {"disabled_when": {"custom": "true"}, "disabled_help": "Custom wording is on"}
        shown = [key for key in NAME_PLACES if key != "off"]
        numbered = [key for key in FORMATS if key != "none"]
        sample_day = text_vars.CARD_SAMPLE["originally_available"]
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
                     "An episode the server only calls Episode 5 or TBA keeps its number alone. "
                     "A name too wide for the card gets smaller so the badge stays 35 px in from the sides. "
                     "On Jellyfin it stays 35 px inside the dotted lines."},
            {"kind": "select", "key": "separator", "label": "Between them", "section": "Episode name", **own,
             "show_when": {"name": _SAME_LINE, "number": numbered},
             "options": [{"value": key, "label": label} for key, (_sign, label) in SEPARATORS.items()],
             "help": "What stands between the number and the name."},
            {"kind": "number", "key": "name_gap", "label": "Spacing", "section": "Episode name", "min": NAME_GAP_RANGE[0], "max": NAME_GAP_RANGE[1], **own,
             "show_when": {"name": shown, "number": numbered},
             "help": "Moves the number and the name further apart, in px of a 1920×1080 card. A negative number brings them closer."},
            {"kind": "pair", "key": "name_length", "label": "Long names", "section": "Episode name", "compact": True, "show_when": {"name": shown}, "pair": [
                {"kind": "number", "key": "name_split", "label": "Split at", "min": 0, "max": NAME_LIMIT_MAX, **own,
                 "help": "A name longer than this many characters goes over two rows. 0 never splits a name."},
                {"kind": "number", "key": "name_limit", "label": "Cut at", "min": 0, "max": NAME_LIMIT_MAX, **own,
                 "help": "A name longer than this many characters is cut short. 0 keeps every name whole."},
            ]},
            {"kind": "toggle", "key": "specials", "label": "Specials too", "section": "Specials",
             "help": "Also badge the episodes of the Specials season (season 0)."},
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
            "name_split": whole("name_split", 0, NAME_LIMIT_MAX),
            "name_limit": whole("name_limit", 0, NAME_LIMIT_MAX),
            "capitals": _flag(raw.get("capitals"), defaults["capitals"]),
            "specials": _flag(raw.get("specials"), defaults["specials"]),
            "custom": _flag(raw.get("custom"), defaults["custom"]),
            "text": str(raw.get("text", defaults["text"]) or "").strip()[:TEXT_LIMIT],
        }

    def needs_for(self, options: Dict[str, Any]) -> tuple:
        if not options.get("custom"):
            return ()
        return tuple(need for need in text_vars.needs(str(options.get("text") or "")) if need != "tmdb")  # TMDB's score is the show's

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
    def _picked(options: Dict[str, Any], number: str, name: str) -> Optional[OverlayBadge]:
        """The badge the choices make of an episode's number and name (either may be empty)."""
        place = options.get("name", "off")
        name = "" if place == "off" or _STAND_IN_NAME.fullmatch(name.strip()) else _short(name.strip(), int(options.get("name_limit") or 0))
        split_at = int(options.get("name_split") or 0)

        def fitted(rows: List[str]) -> str:
            """The name's rows, made smaller on the card when they would run too close to its sides."""
            return TEXT_FIT + "\n".join(rows) + TEXT_FIT_END

        if not number or not name:
            text = number or (fitted(_two_rows(name, split_at)) if name else "")
            return OverlayBadge(key="episode", text=text) if text else None
        # The spacing goes between the number and the name: never between the rows of a split name.
        gap = int(options.get("name_gap") or 0)
        if place in ("above", "below"):
            rows, turn = fitted(_two_rows(name, split_at)), TEXT_GAP_BREAK if gap else "\n"
            return OverlayBadge(key="episode", text=f"{rows}{turn}{number}" if place == "above" else f"{number}{turn}{rows}", gap=gap)
        sign = SEPARATORS.get(str(options.get("separator")), SEPARATORS["dot"])[0]
        beside = len(number) + len(sign)  # what the number's row carries besides its part of the name
        rows = fitted(_two_rows(name, split_at, *((beside, 0) if place == "after" else (0, beside))))
        if gap:
            sign = sign.replace(" ", TEXT_GAP)  # the spaces beside the separator take the spacing
        return OverlayBadge(key="episode", text=f"{number}{sign}{rows}" if place == "after" else f"{rows}{sign}{number}", gap=gap)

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
        return self._cased(self._picked(options, number, str(text_vars.CARD_SAMPLE["title"])), options)

    def resolve(self, ctx: ItemContext, options: Dict[str, Any], meta: Dict[str, Any]) -> Optional[OverlayBadge]:
        if not ctx.is_episode or (ctx.season_number == 0 and not options.get("specials", True)):
            return None
        if options.get("custom"):
            text = self._worded(str(options.get("text") or ""), text_vars.values(ctx, meta))
            return self._cased(OverlayBadge(key="episode", text=text) if text else None, options)
        number = self._number_part(options, lambda style: text_vars.render(style, ctx, meta) or "", _aired(ctx))
        return self._cased(self._picked(options, number, str(ctx.episode_title or "")), options)
