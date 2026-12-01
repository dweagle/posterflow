"""Languages badge: a flag and a code for each language the media has audio or subtitles in,
the way Kometa's default languages overlay shows them.

The languages are read from the media server's audio or subtitle tracks. A show or a season
has a language when enough of its episodes do (see media.spoken). Every language has a
country's flag, a code and a priority, and can be switched off (a new overlay starts with
Kometa's six: en, de, fr, es, pt, ja). The ones found are drawn highest priority first, up
to a limit, stacked or side by side, each in its own box. Kometa's three styles: round flags
in a rounded box, square flags in a square box, and square flags in a rounded box (half).
The flags are Kometa's two sets, bundled under backend/assets/overlays/languages/<set>/
<country>.png, 102 x 60 each. A file with the same path under config/overlays/languages
replaces the bundled one. Several Languages overlays may cover one library (audio in one
corner, subtitles in another), so each draws its own badge.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from ..base import (
    CANVAS_CARD,
    CANVAS_POSTER,
    DEFAULT_PLACEMENT,
    ItemContext,
    OverlayBadge,
    OverlayType,
    TARGET_EPISODE,
    TARGET_MOVIE,
    TARGET_SEASON,
    TARGET_SHOW,
)
from ..images import ImageLibrary
from ..media import DEFAULT_PERCENT, spoken

IMAGES = ImageLibrary("languages", frame=(102, 60), sets=(("round", "Round"), ("square", "Square")), noun="flag")

# value, label, the flag set it draws, whether its box has round corners
STYLES = [("round", "Round", "round", True), ("square", "Square", "square", False), ("half", "Half", "square", True)]
_STYLE_KEYS = [s[0] for s in STYLES]
_FLAG_SET = {key: image_set for key, _label, image_set, _round in STYLES}
_SQUARE_BOX = [key for key, _label, _set, rounded in STYLES if not rounded]
SOURCES = [("audio", "Audio tracks"), ("subtitle", "Subtitles")]
CODES = [("right", "Right of the flag"), ("left", "Left of the flag"), ("none", "Hidden")]
LAYOUTS = [("stack", "Stacked"), ("row", "Side by side")]
MAX_LIMIT = 10
TEXT_LIMIT = 8
_FLAG_HEIGHT = 60  # the flags' own height
_CODE_GAP = 10     # between a 60 px flag and its code; it grows with the flag
_BOX_GAP = 1       # between two boxes

# code (as the media servers report it), name, the country whose flag it gets, priority: Kometa's list and weights.
LANGUAGES = [
    ("en", "English", "us", 610),
    ("de", "German", "de", 600),
    ("fr", "French", "fr", 590),
    ("es", "Spanish", "es", 580),
    ("pt", "Portuguese", "pt", 570),
    ("ja", "Japanese", "jp", 560),
    ("ko", "Korean", "kr", 550),
    ("zh", "Chinese", "cn", 540),
    ("da", "Danish", "dk", 530),
    ("ru", "Russian", "ru", 520),
    ("it", "Italian", "it", 510),
    ("hi", "Hindi", "in", 500),
    ("te", "Telugu", "in", 490),
    ("fa", "Farsi", "ir", 480),
    ("th", "Thai", "th", 470),
    ("nl", "Dutch", "nl", 460),
    ("no", "Norwegian", "no", 450),
    ("is", "Icelandic", "is", 440),
    ("sv", "Swedish", "se", 430),
    ("tr", "Turkish", "tr", 420),
    ("pl", "Polish", "pl", 410),
    ("cs", "Czech", "cz", 400),
    ("uk", "Ukrainian", "ua", 390),
    ("hu", "Hungarian", "hu", 380),
    ("ar", "Arabic", "eg", 370),
    ("bg", "Bulgarian", "bg", 360),
    ("bn", "Bengali", "bd", 350),
    ("bs", "Bosnian", "ba", 340),
    ("ca", "Catalan", "ad", 330),
    ("cy", "Welsh", "gb", 320),
    ("el", "Greek", "gr", 310),
    ("et", "Estonian", "ee", 300),
    ("eu", "Basque", "es", 290),
    ("fi", "Finnish", "fi", 280),
    ("tl", "Tagalog", "ph", 270),
    ("fil", "Filipino", "ph", 265),
    ("gl", "Galician", "es", 260),
    ("he", "Hebrew", "il", 250),
    ("hr", "Croatian", "hr", 240),
    ("id", "Indonesian", "id", 230),
    ("ka", "Georgian", "ge", 220),
    ("kk", "Kazakh", "kz", 210),
    ("kn", "Kannada", "in", 200),
    ("la", "Latin", "it", 190),
    ("lt", "Lithuanian", "lt", 180),
    ("lv", "Latvian", "lv", 170),
    ("mk", "Macedonian", "mk", 160),
    ("ml", "Malayalam", "in", 150),
    ("mr", "Marathi", "in", 140),
    ("ms", "Malay", "my", 130),
    ("nb", "Norwegian Bokmål", "no", 120),
    ("nn", "Norwegian Nynorsk", "no", 110),
    ("pa", "Punjabi", "in", 100),
    ("ro", "Romanian", "ro", 90),
    ("sk", "Slovak", "sk", 80),
    ("sl", "Slovenian", "si", 70),
    ("sq", "Albanian", "al", 60),
    ("sr", "Serbian", "rs", 50),
    ("sw", "Swahili", "tz", 40),
    ("so", "Somali", "so", 35),
    ("ta", "Tamil", "in", 30),
    ("dz", "Dzongkha", "bt", 24),
    ("st", "Southern Sotho", "ls", 23),
    ("hy", "Armenian", "am", 22),
    ("si", "Sinhala", "lk", 21),
    ("ur", "Urdu", "pk", 20),
    ("ay", "Aymara", "bo", 19),
    ("ga", "Irish", "ie", 18),
    ("li", "Limburgish", "be", 17),
    ("km", "Khmer", "kh", 16),
    ("vi", "Vietnamese", "vn", 15),
    ("mn", "Mongolian", "mn", 14),
    ("af", "Afrikaans", "za", 13),
    ("bm", "Bambara", "ml", 12),
    ("ln", "Lingala", "cd", 11),
    ("wo", "Wolof", "sn", 10),
    ("lo", "Lao", "la", 9),
    ("myn", "Mayan", "mx", 8),
    ("iu", "Inuktitut", "ca", 7),
    ("rom", "Romani", "ro", 6),
    ("am", "Amharic", "et", 5),
    ("su", "Sundanese", "id", 4),
    ("zu", "Zulu", "za", 3),
    ("lb", "Luxembourgish", "lu", 2),
    ("mos", "Mossi", "bf", 1),
]
LANGUAGE_KEYS = [d[0] for d in LANGUAGES]
START_ON = ("en", "de", "fr", "es", "pt", "ja")  # the languages a new overlay starts with: Kometa's own six
_NAMES = {d[0]: d[1] for d in LANGUAGES}

# A server that gives a three-letter code, or an older two-letter one: the language it stands for.
_ALIASES = {
    "afr": "af", "alb": "sq", "amh": "am", "ara": "ar", "arm": "hy", "aym": "ay", "bam": "bm", "baq": "eu", "ben": "bn", "bos": "bs", "bul": "bg",
    "cat": "ca", "ces": "cs", "chi": "zh", "cym": "cy", "cze": "cs", "dan": "da", "deu": "de", "dut": "nl", "dzo": "dz", "ell": "el", "eng": "en",
    "est": "et", "eus": "eu", "fas": "fa", "fin": "fi", "fra": "fr", "fre": "fr", "geo": "ka", "ger": "de", "gle": "ga", "glg": "gl", "gre": "el",
    "heb": "he", "hin": "hi", "hrv": "hr", "hun": "hu", "hye": "hy", "ice": "is", "iku": "iu", "ind": "id", "isl": "is", "ita": "it", "jpn": "ja",
    "kan": "kn", "kat": "ka", "kaz": "kk", "khm": "km", "kor": "ko", "lao": "lo", "lat": "la", "lav": "lv", "lim": "li", "lin": "ln", "lit": "lt",
    "ltz": "lb", "mac": "mk", "mal": "ml", "mar": "mr", "may": "ms", "mkd": "mk", "mon": "mn", "msa": "ms", "nld": "nl", "nno": "nn", "nob": "nb",
    "nor": "no", "pan": "pa", "per": "fa", "pol": "pl", "por": "pt", "ron": "ro", "rum": "ro", "rus": "ru", "sin": "si", "slk": "sk", "slo": "sk",
    "slv": "sl", "som": "so", "sot": "st", "spa": "es", "sqi": "sq", "srp": "sr", "sun": "su", "swa": "sw", "swe": "sv", "tam": "ta", "tel": "te",
    "tgl": "tl", "tha": "th", "tur": "tr", "ukr": "uk", "urd": "ur", "vie": "vi", "wel": "cy", "wol": "wo", "zho": "zh", "zul": "zu",
    "cmn": "zh", "yue": "zh", "iw": "he",
}

# The bundled flags: country code (the file's name) and the country's name.
COUNTRIES = {
    "ad": "Andorra", "ae": "United Arab Emirates", "af": "Afghanistan", "ag": "Antigua and Barbuda", "ai": "Anguilla", "al": "Albania",
    "am": "Armenia", "ao": "Angola", "ar": "Argentina", "at": "Austria", "au": "Australia", "az": "Azerbaijan", "ba": "Bosnia and Herzegovina",
    "bb": "Barbados", "bd": "Bangladesh", "be": "Belgium", "bf": "Burkina Faso", "bg": "Bulgaria", "bh": "Bahrain", "bi": "Burundi", "bj": "Benin",
    "bn": "Brunei", "bo": "Bolivia", "br": "Brazil", "bs": "Bahamas", "bt": "Bhutan", "bw": "Botswana", "by": "Belarus", "bz": "Belize",
    "ca": "Canada", "cd": "DR Congo", "cf": "Central African Republic", "cg": "Congo", "ch": "Switzerland", "ci": "Ivory Coast", "cl": "Chile",
    "cm": "Cameroon", "cn": "China", "co": "Colombia", "cr": "Costa Rica", "cu": "Cuba", "cv": "Cape Verde", "cw": "Curacao", "cy": "Cyprus",
    "cz": "Czechia", "dd": "East Germany", "de": "Germany", "dj": "Djibouti", "dk": "Denmark", "dm": "Dominica", "do": "Dominican Republic",
    "dz": "Algeria", "ec": "Ecuador", "ee": "Estonia", "eg": "Egypt", "er": "Eritrea", "es": "Spain", "et": "Ethiopia", "fi": "Finland",
    "fj": "Fiji", "fm": "Micronesia", "fr": "France", "ga": "Gabon", "gb": "United Kingdom", "gd": "Grenada", "ge": "Georgia", "gh": "Ghana",
    "gm": "Gambia", "gn": "Guinea", "gq": "Equatorial Guinea", "gr": "Greece", "gt": "Guatemala", "gw": "Guinea-Bissau", "gy": "Guyana",
    "hk": "Hong Kong", "hn": "Honduras", "hr": "Croatia", "ht": "Haiti", "hu": "Hungary", "id": "Indonesia", "ie": "Ireland", "il": "Israel",
    "in": "India", "iq": "Iraq", "ir": "Iran", "is": "Iceland", "it": "Italy", "jm": "Jamaica", "jo": "Jordan", "jp": "Japan", "ke": "Kenya",
    "kg": "Kyrgyzstan", "kh": "Cambodia", "ki": "Kiribati", "km": "Comoros", "kn": "Saint Kitts and Nevis", "kp": "North Korea", "kr": "South Korea",
    "kw": "Kuwait", "kz": "Kazakhstan", "la": "Laos", "lb": "Lebanon", "lc": "Saint Lucia", "li": "Liechtenstein", "lk": "Sri Lanka",
    "lr": "Liberia", "ls": "Lesotho", "lt": "Lithuania", "lu": "Luxembourg", "lv": "Latvia", "ly": "Libya", "ma": "Morocco", "mc": "Monaco",
    "md": "Moldova", "me": "Montenegro", "mg": "Madagascar", "mh": "Marshall Islands", "mk": "North Macedonia", "ml": "Mali", "mm": "Myanmar",
    "mn": "Mongolia", "mo": "Macau", "mr": "Mauritania", "mt": "Malta", "mu": "Mauritius", "mv": "Maldives", "mw": "Malawi", "mx": "Mexico",
    "my": "Malaysia", "mz": "Mozambique", "na": "Namibia", "ne": "Niger", "ng": "Nigeria", "ni": "Nicaragua", "nl": "Netherlands", "no": "Norway",
    "np": "Nepal", "nr": "Nauru", "nz": "New Zealand", "om": "Oman", "pa": "Panama", "pe": "Peru", "pg": "Papua New Guinea", "ph": "Philippines",
    "pk": "Pakistan", "pl": "Poland", "pr": "Puerto Rico", "ps": "Palestine", "pt": "Portugal", "pw": "Palau", "py": "Paraguay", "qa": "Qatar",
    "ro": "Romania", "rs": "Serbia", "ru": "Russia", "rw": "Rwanda", "sa": "Saudi Arabia", "sb": "Solomon Islands", "sc": "Seychelles",
    "sd": "Sudan", "se": "Sweden", "sg": "Singapore", "si": "Slovenia", "sk": "Slovakia", "sl": "Sierra Leone", "sm": "San Marino", "sn": "Senegal",
    "so": "Somalia", "sr": "Suriname", "ss": "South Sudan", "st": "Sao Tome and Principe", "sv": "El Salvador", "sy": "Syria", "sz": "Eswatini",
    "td": "Chad", "tg": "Togo", "th": "Thailand", "tj": "Tajikistan", "tl": "Timor-Leste", "tm": "Turkmenistan", "tn": "Tunisia", "to": "Tonga",
    "tr": "Turkey", "tt": "Trinidad and Tobago", "tv": "Tuvalu", "tw": "Taiwan", "tz": "Tanzania", "ua": "Ukraine", "ug": "Uganda",
    "us": "United States", "uy": "Uruguay", "uz": "Uzbekistan", "va": "Vatican City", "vc": "Saint Vincent and the Grenadines", "ve": "Venezuela",
    "vn": "Vietnam", "vu": "Vanuatu", "ws": "Samoa", "xk": "Kosovo", "ye": "Yemen", "za": "South Africa", "zm": "Zambia", "zw": "Zimbabwe",
}
_COUNTRY_ORDER = sorted(COUNTRIES, key=lambda code: COUNTRIES[code])


def language_of(code: Any) -> str:
    """The table's code for a language as a media server reports it ('' when it has no row)."""
    code = str(code or "").strip().lower()
    code = _ALIASES.get(code, code)
    return code if code in _NAMES else ""


def _whole(value: Any, default: int, low: int, high: int) -> int:
    try:
        return max(low, min(high, int(value)))
    except (TypeError, ValueError):
        return default


def _pick(value: Any, choices: List[tuple], default: str) -> str:
    value = str(value or "")
    return value if value in [c[0] for c in choices] else default


class LanguagesOverlay(OverlayType):
    key = "languages"
    label = "Languages"
    description = "A flag and a code for each language the media has audio or subtitles in."
    order = 62
    targets = (TARGET_MOVIE, TARGET_SHOW, TARGET_SEASON, TARGET_EPISODE)
    needs = ("media",)
    multi = True  # audio flags and subtitle flags can sit on one poster, each from its own overlay
    hidden_placement_when = {"back_radius": {"style": _SQUARE_BOX}}  # a square style's box has square corners
    images = IMAGES

    def image_items(self) -> List[tuple]:
        return [(code, COUNTRIES[code]) for code in _COUNTRY_ORDER]

    def default_placement(self) -> Dict[str, Any]:
        return {
            **DEFAULT_PLACEMENT,
            "horizontal_align": "left",
            "horizontal_offset": 35,
            "vertical_align": "top",
            "vertical_offset": 35,
            "font": "Inter-Bold",  # Kometa's lettering, bundled
            "font_weight": "",
            "font_size": 50,
            "letter_spacing": 0,
            # Kometa's box: translucent black, the flag against its edge, 190 wide for a two-letter code.
            "back_enabled": True,
            "back_style": "solid",
            "back_color": "#00000099",
            "back_padding": 0,
            "back_radius": 26,
            "back_min_width": 190,
            "back_max_width": 0,
        }

    def default_options(self) -> Dict[str, Any]:
        return {
            "style": "round",
            "flag_height": _FLAG_HEIGHT,
            "source": "audio",
            "limit": 3,
            "code": "right",
            "lowercase": False,
            "layout": "stack",
            "episode_percent": DEFAULT_PERCENT,
            "apply_to_seasons": False,
            "languages": {code: {"enabled": code in START_ON, "text": code.upper(), "flag": flag, "priority": priority} for code, _name, flag, priority in LANGUAGES},
        }

    def schema(self) -> List[Dict[str, Any]]:
        layout = {"kind": "select", "key": "layout", "label": "Layout", "options": [{"value": v, "label": l} for v, l in LAYOUTS],
                  "help": "Stacked puts each language under the one before it. Side by side puts them on one line."}
        columns = [
            {"kind": "text", "key": "text", "label": "Code", "max": TEXT_LIMIT, "help": "What is written beside the flag. Leave it blank for the language's own code."},
            {"kind": "select", "key": "flag", "label": "Flag", "options_from": "countries", "help": "The country whose flag stands for the language."},
            {"kind": "number", "key": "priority", "label": "Priority", "min": 0, "max": 1000, "help": "Higher is drawn first, and kept when there are more languages than the limit."},
        ]
        plain = [{k: v for k, v in column.items() if k != "help"} for column in columns]  # the headings take the first row's help: 84 more copies are dead weight
        return [
            {"kind": "select", "key": "code", "label": "Language code", "section": "Flags", "in_text_card": True,
             "options": [{"value": v, "label": l} for v, l in CODES],
             "help": "Where the code (EN, JA) is written. Hidden draws the flags alone."},
            {"kind": "toggle", "key": "lowercase", "label": "Lowercase", "section": "Flags", "in_text_card": "cell",
             "help": "Writes the codes in small letters: en instead of EN."},
            {"kind": "pair", "key": "style_height", "label": "Style and flag height", "section": "Flags", "pair": [
                {"kind": "select", "key": "style", "label": "Style", "options": [{"value": v, "label": l} for v, l, _s, _r in STYLES],
                 "help": "Round: round flags in a rounded box. Square: square flags in a square box. Half: square flags in a rounded box. "
                         "The Backdrop card sets the box, and how round its corners are."},
                {"kind": "number", "key": "flag_height", "label": "Flag height", "min": 20, "max": 300,
                 "help": "Height of a flag in px of a 1000x1500 poster. The width follows. 60 is the flags' own size."},
            ]},
            {"kind": "pair", "key": "source_limit", "label": "Source and limit", "section": "Flags", "pair": [
                {"kind": "select", "key": "source", "label": "Read from", "options": [{"value": v, "label": l} for v, l in SOURCES],
                 "help": "Which tracks of the media the languages are read from. Add a second Languages overlay to show both."},
                {"kind": "number", "key": "limit", "label": "Most shown", "min": 1, "max": MAX_LIMIT,
                 "help": "The most languages one badge shows. With more, the ones with the highest priority are kept."},
            ]},
            {"kind": "pair", "key": "layout_share", "label": "Layout and episode share", "section": "Flags", "canvas": CANVAS_POSTER, "pair": [
                layout,
                {"kind": "number", "key": "episode_percent", "label": "Share (%)", "min": 1, "max": 100,
                 "help": "A show or season gets a language when at least this share of its episodes has it."},
            ]},
            {**layout, "section": "Flags", "canvas": CANVAS_CARD},
            {"kind": "images", "key": "flags", "label": "Custom flags", "section": "Custom flags", "set_option": "style", "set_map": dict(_FLAG_SET), "noun": "flag",
             "help": "Replace a bundled flag of the chosen style with your own image. Round and Square each have their own flags. Half draws the square ones. "
                     "Your image is fitted onto the 102 x 60 frame the bundled ones use and kept in config/overlays/languages."},
            {"kind": "toggle", "key": "apply_to_seasons", "label": "Season posters too", "section": "Seasons", "canvas": CANVAS_POSTER,
             "help": "Also badge each season poster, judged by that season's episodes."},
            {
                "kind": "states",
                "key": "languages",
                "label": "Languages",
                "item_label": "Language",
                "split": 2,
                "help": "Only the languages that are switched on are drawn. The ones found are drawn highest priority first.",
                # One list of countries for every row's Flag column.
                "choices": {"countries": [{"value": code, "label": COUNTRIES[code]} for code in _COUNTRY_ORDER]},
                "items": [{"key": code, "label": f"{name} ({code})", "fields": plain if at else columns} for at, (code, name, _flag, _priority) in enumerate(LANGUAGES)],
            },
        ]

    def normalize_options(self, raw: Any) -> Dict[str, Any]:
        defaults = self.default_options()
        if not isinstance(raw, dict):
            return defaults
        out = dict(defaults)
        out["style"] = _pick(raw.get("style"), STYLES, defaults["style"])
        out["source"] = _pick(raw.get("source"), SOURCES, defaults["source"])
        out["code"] = _pick(raw.get("code"), CODES, defaults["code"])
        out["layout"] = _pick(raw.get("layout"), LAYOUTS, defaults["layout"])
        for key, low, high in (("flag_height", 20, 300), ("limit", 1, MAX_LIMIT), ("episode_percent", 1, 100)):
            out[key] = _whole(raw.get(key, defaults[key]), defaults[key], low, high)
        for key in ("lowercase", "apply_to_seasons"):
            value = raw.get(key, defaults[key])
            out[key] = value if isinstance(value, bool) else str(value).lower() == "true"
        rows: Dict[str, Any] = {}
        raw_rows = raw.get("languages") if isinstance(raw.get("languages"), dict) else {}
        for code, default_row in defaults["languages"].items():
            row = raw_rows.get(code) if isinstance(raw_rows.get(code), dict) else {}
            enabled = row.get("enabled", default_row["enabled"])
            flag = str(row.get("flag") or "").strip().lower()
            rows[code] = {
                "enabled": enabled if isinstance(enabled, bool) else str(enabled).lower() == "true",
                "text": str(row.get("text", default_row["text"]) or "").strip()[:TEXT_LIMIT] or default_row["text"],
                "flag": flag if flag in COUNTRIES else default_row["flag"],
                "priority": _whole(row.get("priority", default_row["priority"]), default_row["priority"], 0, 1000),
            }
        out["languages"] = rows
        return out

    @staticmethod
    def _ranked(options: Dict[str, Any]) -> List[str]:
        """The languages that are switched on, highest priority first (the table's order on a tie)."""
        rows = options.get("languages") or {}
        keys = [code for code in LANGUAGE_KEYS if (rows.get(code) or {}).get("enabled", True)]
        return sorted(keys, key=lambda code: (-int((rows.get(code) or {}).get("priority") or 0), LANGUAGE_KEYS.index(code)))

    def variants(self, options: Dict[str, Any]) -> List[Dict[str, Any]]:
        # A badge of 1 to MAX_LIMIT languages, the fullest first. The page keeps the ones the limit being edited allows.
        out = []
        for count in range(MAX_LIMIT, 0, -1):
            label = f"{count} language{'s' if count != 1 else ''}"
            out.append({"key": str(count), "label": label, "option": "limit", "labels": {str(limit): label for limit in range(count, MAX_LIMIT + 1)}})
        return out

    def resolve_variant(self, variant: str, options: Dict[str, Any]) -> Optional[OverlayBadge]:
        limit = int(options.get("limit") or 1)
        count = min(int(variant), limit) if str(variant).isdigit() and int(variant) > 0 else limit
        return self._badge(self._ranked(options)[:count], options)

    def resolve(self, ctx: ItemContext, options: Dict[str, Any], meta: Dict[str, Any]) -> Optional[OverlayBadge]:
        if ctx.is_season and not options.get("apply_to_seasons"):
            return None
        found = {language_of(code) for code in spoken(ctx.media, str(options.get("source") or "audio"), episodes=ctx.by_episodes, percent=options.get("episode_percent"))}
        codes = [code for code in self._ranked(options) if code in found]
        return self._badge(codes[:int(options.get("limit") or 1)], options)

    @staticmethod
    def _badge(codes: List[str], options: Dict[str, Any]) -> Optional[OverlayBadge]:
        """One box per language: its flag, and its code unless the codes are hidden."""
        style = str(options.get("style") or "round")
        rows = options.get("languages") or {}
        coded = options.get("code") != "none"
        cells, stamps = [], []
        for code in codes:
            row = rows.get(code) or {}
            path = IMAGES.path(str(row.get("flag") or ""), _FLAG_SET.get(style, IMAGES.default_set))
            text = str(row.get("text") or code.upper()) if coded else ""
            if path is None and not text:
                continue
            cells.append((str(path) if path else "", text.lower() if options.get("lowercase") else text))
            stamps.append(IMAGES.stamp(path) if path else "")
        if not cells:
            return None
        height = int(options.get("flag_height") or _FLAG_HEIGHT)
        overrides: Dict[str, Any] = {}
        if style in _SQUARE_BOX:
            overrides["back_radius"] = 0
        if not coded:
            overrides["back_min_width"] = 0  # the minimum width is a coded box's: a flag alone fills its box
        return OverlayBadge(
            key="", text=", ".join(code.upper() for code in codes), cells=tuple(cells), image_stamp="+".join(stamps), placement_overrides=overrides,
            cell_style={"image_height": height, "gap": max(1, round(_CODE_GAP * height / _FLAG_HEIGHT)), "spacing": _BOX_GAP,
                        "across": options.get("layout") == "row", "image_side": "right" if options.get("code") == "left" else "left"},
        )
