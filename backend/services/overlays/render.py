"""Draws a text badge (backdrop + text) onto a poster or an episode card.

Geometry is expressed in Kometa's 1000x1500 poster space and scaled to the actual image,
so the same placement lands in the same spot on a 2000x3000 poster. An episode card is
measured in 1920x1080 instead (`ref_width`, see base.CANVAS_SIZES). The badge is drawn at 2x and
downsampled so rounded corners stay smooth.
"""

from __future__ import annotations

import math
import os
import re
import unicodedata
from dataclasses import replace
from functools import lru_cache
from typing import Any, Dict, List, Optional, Tuple

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont

from services.border_replacer import _rounded_box_mask
from services.poster_borders import NO_SHAPE, Shape
from services.text_logo import BUNDLED_FONT_DIR, _resolve_font

from .base import OverlayBadge, SIDE_MARGIN, TEXT_FIT, TEXT_FIT_ALT, TEXT_FIT_END, TEXT_GAP, TEXT_GAP_BREAK

REF_WIDTH = 1000
REF_HEIGHT = 1500
_SUPERSAMPLE = 2
LINE_GAP = 0.6  # between the lines of a badge that stacks them, in capital heights
_FALLBACK_FONTS = ["RobotoCondensed-Variable", "LiberationSans-Regular", "BebasNeue-Regular"]
# The bundled collection that writes Japanese, Korean and Chinese, and where each face is in it (OverlayBadge.cjk). The first draws where none is named.
_CJK_FONT = str(BUNDLED_FONT_DIR / "fallback" / "NotoSansCJK-Bold.ttc")
_CJK_FACES = {"jp": 0, "kr": 1, "sc": 2, "tc": 3, "hk": 4}
# Bundled fonts that stand in, in this order, for a character the badge's own font has no glyph for
_GLYPH_FALLBACKS = ("fallback/DejaVuSans.ttf", "LiberationSans-Regular.ttf", "fallback/NotoSansCJK-Bold.ttc")

Rect = Tuple[int, int, int, int]  # x, y, w, h in reference space


def parse_color(value: Optional[str], default: Tuple[int, int, int, int] = (0, 0, 0, 0)) -> Tuple[int, int, int, int]:
    """'#RRGGBB' / '#RRGGBBAA' → RGBA tuple. Anything else → default."""
    raw = str(value or "").strip()
    if not re.fullmatch(r"#(?:[0-9a-fA-F]{6}|[0-9a-fA-F]{8})", raw):
        return default
    raw = raw[1:]
    r, g, b = (int(raw[i:i + 2], 16) for i in (0, 2, 4))
    a = int(raw[6:8], 16) if len(raw) == 8 else 255
    return (r, g, b, a)


def resolve_font_path(font_id: Optional[str]) -> str:
    candidates = ([font_id] if font_id else []) + _FALLBACK_FONTS
    path = _resolve_font(candidates)
    if path is None:
        raise RuntimeError("No overlay font found (bundled fonts missing)")
    return str(path)


@lru_cache(maxsize=128)
def _cached_font(path: str, size: int, weight: str, cjk: str, index: int) -> ImageFont.FreeTypeFont:
    font = ImageFont.truetype(path, size, index=index)
    font.cjk = cjk  # read back by _font_for
    if weight:
        try:
            names = [n.decode() if isinstance(n, bytes) else str(n) for n in font.get_variation_names()]
            match = next((n for n in names if n.lower() == weight.lower()), None)
            if match:
                font.set_variation_by_name(match)
        except OSError:
            pass  # not a variable font
    return font


def _load_font(path: str, size: int, weight: str, cjk: str = "") -> ImageFont.FreeTypeFont:
    """The font at a size and weight. `cjk` names the face that stands in for the Chinese,
    Japanese and Korean characters it lacks."""
    return _cached_font(path, size, weight, cjk if cjk in _CJK_FACES else "", 0)


def _glyph_print(font: ImageFont.FreeTypeFont, ch: str) -> Tuple[Tuple[int, int], bytes, float]:
    mask = font.getmask(ch)
    return mask.size, bytes(mask), font.getlength(ch)


@lru_cache(maxsize=32)
def _glyph_probe(path: str) -> Tuple[ImageFont.FreeTypeFont, Tuple[Tuple[int, int], bytes, float]]:
    """A small instance of the font, and what it draws for a character it does not have."""
    font = ImageFont.truetype(path, 48)
    return font, _glyph_print(font, "\uFFFE")  # U+FFFE is no character, so no font carries it


@lru_cache(maxsize=4096)
def _has_glyph(path: str, ch: str) -> bool:
    font, missing = _glyph_probe(path)
    return _glyph_print(font, ch) != missing


@lru_cache(maxsize=1)
def _glyph_fallbacks() -> Tuple[str, ...]:
    return tuple(str(BUNDLED_FONT_DIR / name) for name in _GLYPH_FALLBACKS if (BUNDLED_FONT_DIR / name).is_file())


def _font_for(ch: str, font: ImageFont.FreeTypeFont) -> ImageFont.FreeTypeFont:
    """The font that draws `ch`: the badge's own, or a bundled stand-in at the same size when
    that font has no glyph for it (a symbol such as ● would come out as an empty box)."""
    stand_in = _stand_in_path(str(font.path), ch)
    if not stand_in:
        return font
    return _cached_font(stand_in, int(font.size), "", "", _CJK_FACES.get(getattr(font, "cjk", ""), 0) if stand_in == _CJK_FONT else 0)


def _stand_in_path(path: str, ch: str) -> Optional[str]:
    """The bundled font that draws `ch` in place of the font at `path`; None when that font
    draws it itself, or when no bundled font has it either."""
    if ch.isspace() or unicodedata.category(ch) == "Cc" or _has_glyph(path, ch):  # a control character draws nothing
        return None
    return next((fallback for fallback in _glyph_fallbacks() if fallback != path and _has_glyph(fallback, ch)), None)


def stand_in_mark(badge: OverlayBadge, placement: Dict[str, Any]) -> str:
    """'|glyphs=1' when a stand-in font draws part of the badge's text, '' otherwise. It is part
    of an item's signature, so a poster badged while such a character came out as an empty box
    is badged again. Chinese, Japanese or Korean drawn in a named face adds the face
    ('|cjk=sc'): another face draws the characters another way."""
    if badge.image or not badge.text:
        return ""
    path = resolve_font_path(_merged_placement(badge, placement).get("font"))
    kind, stood_in, faces = 0, False, ["", ""]
    for ch in badge.text:
        kind = _PART_KINDS.get(ch, kind)
        stand_in = _stand_in_path(path, ch)
        stood_in = stood_in or bool(stand_in)
        if stand_in == _CJK_FONT:
            faces[kind == 2] = _face(badge.cjk, kind)
    return ("|glyphs=1" if stood_in else "") + (f"|cjk={','.join(faces)}" if any(faces) else "")


@lru_cache(maxsize=4096)
def _ink_rows(font: ImageFont.FreeTypeFont, ch: str, stroke: int) -> Optional[Tuple[int, int]]:
    """Top and bottom row of the character's ink, measured from where it is drawn; None = no ink."""
    mask, (_ox, oy) = font.getmask2(ch, stroke_width=stroke)
    box = mask.getbbox()
    return (int(oy + box[1]), int(oy + box[3])) if box else None


def _glyph_shift(ch: str, font: ImageFont.FreeTypeFont, used: ImageFont.FreeTypeFont) -> float:
    """How far down a stand-in font's glyph is drawn so it lines up with the badge's own font:
    a symbol (●, ★, →) is centered on that font's capitals, anything else shares its baseline."""
    if used is font:
        return 0.0
    if unicodedata.category(ch) in ("So", "Sm"):
        caps, ink = _ink_rows(font, "H", 0), _ink_rows(used, ch, 0)
        if caps and ink:
            return (caps[0] + caps[1]) / 2 - (ink[0] + ink[1]) / 2
    return float(font.getmetrics()[0] - used.getmetrics()[0])


def _ink_span(text: str, font: ImageFont.FreeTypeFont, stroke: int) -> Optional[Tuple[float, float]]:
    """Top and bottom of the text's real ink, from where it is drawn. Descenders and stand-in
    symbols reach past the cap-height band the badge is sized by."""
    rows = []
    for ch in text:
        used = _font_for(ch, font)
        ink = _ink_rows(used, ch, stroke)
        if ink:
            shift = _glyph_shift(ch, font, used)
            rows.append((ink[0] + shift, ink[1] + shift))
    return (min(top for top, _ in rows), max(bottom for _, bottom in rows)) if rows else None


def _text_width(font: ImageFont.FreeTypeFont, text: str, spacing: float) -> float:
    if not text:
        return 0.0
    return sum(_font_for(ch, font).getlength(ch) for ch in text) + spacing * (len(text) - 1)


def _gap_advance(font: ImageFont.FreeTypeFont, spacing: float, gap: float) -> float:
    """What a TEXT_GAP takes between two parts of a line: a space, wider or narrower by `gap`, never less than nothing."""
    return max(0.0, _font_for(" ", font).getlength(" ") + 2 * spacing + gap)


def _line_width(font: ImageFont.FreeTypeFont, line: str, spacing: float, gap: float) -> float:
    parts = line.split(TEXT_GAP)
    return sum(_text_width(font, part, spacing) for part in parts) + _gap_advance(font, spacing, gap) * (len(parts) - 1)


def _draw_spaced(draw: ImageDraw.ImageDraw, x: float, y: float, text: str, font: ImageFont.FreeTypeFont,
                 spacing: float, fill: Tuple[int, int, int, int], stroke_width: int,
                 stroke_fill: Tuple[int, int, int, int]) -> None:
    for ch in text:
        used = _font_for(ch, font)
        draw.text((x, y + _glyph_shift(ch, font, used)), ch, font=used, fill=fill, stroke_width=stroke_width, stroke_fill=stroke_fill)
        x += used.getlength(ch) + spacing


def _has_box(placement: Dict[str, Any]) -> bool:
    """A solid or gradient box behind the badge (the band style draws no box, only the band)."""
    return bool(placement.get("back_enabled", True)) and placement.get("back_style", "solid") != "band"


def _gradient_mask(w: int, h: int, angle_deg: float) -> Image.Image:
    """L mask running 0 → 255 across the box in a CSS-style direction (0° = to top, 90° = to right)."""
    theta = math.radians(angle_deg)
    # Like CSS, the ramp spans the box's extent along the direction (corner to corner at 45°).
    run = max(1, int(round(abs(w * math.sin(theta)) + abs(h * math.cos(theta)))))
    d = max(run, int(math.ceil(math.hypot(w, h))))
    # Build the ramp vertically (black at top → white at bottom = "to bottom", 180°), clamped
    # beyond its ends, then rotate counter-clockwise the rest of the way and crop the box out
    # of the middle. d ≥ the diagonal, so the crop never touches the rotation's empty corners.
    square = Image.new("L", (d, d), 0)
    start_row = (d - run) // 2
    square.paste(255, (0, start_row + run, d, d))
    square.paste(Image.linear_gradient("L").resize((d, run), Image.BILINEAR), (0, start_row))
    square = square.rotate(180 - angle_deg, resample=Image.BILINEAR)
    left, top = (d - w) // 2, (d - h) // 2
    return square.crop((left, top, left + w, top + h))


def _fade_layer(w: int, h: int, color: Tuple[int, int, int, int], angle_deg: float) -> Image.Image:
    """RGBA layer fading `color` to fully transparent across the box along `angle_deg`."""
    mask = _gradient_mask(w, h, angle_deg)
    clear = (color[0], color[1], color[2], 0)
    return Image.composite(Image.new("RGBA", (w, h), clear), Image.new("RGBA", (w, h), color), mask)


def _glow_mask(size: Tuple[int, int], box: Tuple[int, int, int, int], radius: int, reach: int) -> Image.Image:
    """L mask for a solid rounded box that glows out past its edges: a Gaussian falloff that
    is (nearly) gone `reach` px out. Blurring keeps the falloff soft and crease-free."""
    core = Image.new("L", size, 0)
    ImageDraw.Draw(core).rounded_rectangle(box, radius=radius, fill=255)
    if reach <= 0:
        return core
    # Blurring the box itself would leave the glow at 50% right at the box edge (a visible
    # step). Instead blur a box grown by half the reach, with a sigma of a quarter of it: the
    # S-curve then sits ~98% at the box edge and ~2% at the reach, and a small gain lifts the
    # edge to full so the solid box and its glow join without a seam.
    grow, sigma = reach / 2.0, max(0.5, reach / 4.0)
    wide = Image.new("L", size, 0)
    ImageDraw.Draw(wide).rounded_rectangle(
        (box[0] - grow, box[1] - grow, box[2] + grow, box[3] + grow), radius=radius + grow, fill=255)
    at_edge = 0.5 * (1.0 + math.erf((grow / sigma) / math.sqrt(2.0)))  # blurred value at the box edge, 0..1
    lut = [min(255, int(round(v / at_edge))) for v in range(256)]
    return ImageChops.lighter(core, wide.filter(ImageFilter.GaussianBlur(radius=sigma)).point(lut))


# The "soft" band: how much of the fade color is left at 17 evenly spaced steps from the band's
# solid edge to its end. Close to a straight line at first, easing out toward the end.
_SOFT_FADE = (1.0, 0.941, 0.881, 0.817, 0.748, 0.673, 0.599, 0.525, 0.45, 0.376, 0.307, 0.243, 0.178, 0.129, 0.079, 0.04, 0.0)


def _soft_fade(coverage: float) -> float:
    """`coverage` is the straight-line fade (1 at the solid edge, 0 at the end); the soft value for it."""
    pos = (1.0 - max(0.0, min(1.0, coverage))) * (len(_SOFT_FADE) - 1)
    i = min(len(_SOFT_FADE) - 2, int(pos))
    return _SOFT_FADE[i] + (_SOFT_FADE[i + 1] - _SOFT_FADE[i]) * (pos - i)


def _fade_color(merged: Dict[str, Any]) -> Tuple[int, int, int, int]:
    return parse_color(merged.get("gradient_start") or merged["back_color"])


def _band_edge(merged: Dict[str, Any]) -> str:
    return "bottom" if merged.get("gradient_band_edge") == "bottom" else "top"


def _paste_band(canvas: Image.Image, merged: Dict[str, Any], scale: float, border: Shape = NO_SHAPE) -> None:
    """The edge band behind the badge: solid `gradient_band_offset` px in from its edge (the top
    one, or the bottom one: `gradient_band_edge`), fading to clear over `gradient_band_height`
    px toward the middle, narrowed by the left/right insets. A bottom band is the top one mirrored.
    `border` is the poster's rounded border, in reference px: the band stays on the art inside
    it, following its corners."""
    x0 = int(round(merged["gradient_band_left"] * scale))
    x1 = canvas.width - int(round(merged["gradient_band_right"] * scale))
    y0 = int(round(merged["gradient_band_offset"] * scale))
    y1 = min(canvas.height, y0 + max(1, int(round(merged["gradient_band_height"] * scale))))
    if x1 <= x0 or y1 <= y0:
        return
    color = _fade_color(merged)
    band = _fade_layer(x1 - x0, y1 - y0, color, 180)  # solid at the top, clear at the bottom
    if merged.get("gradient_band_curve") == "soft" and color[3] > 0:
        band.putalpha(band.getchannel("A").point([int(round(color[3] * _soft_fade(v / color[3]))) for v in range(256)]))
    if _band_edge(merged) == "bottom":
        band, y0 = band.transpose(Image.FLIP_TOP_BOTTOM), canvas.height - y1
    width, radius = int(round(border[0] * scale)), int(round(border[1] * scale))
    if radius > 0:
        # The same mask the border pass cut the art with: nothing on the band or its corner fill.
        art = _rounded_box_mask(canvas.size, (width, width, canvas.width - width - 1, canvas.height - width - 1), radius)
        band.putalpha(ImageChops.multiply(band.getchannel("A"), art.crop((x0, y0, x0 + band.width, y0 + band.height))))
    canvas.paste(band, (x0, y0), band)


def _face(cjk: tuple, kind: int) -> str:
    """The face (OverlayBadge.cjk) for a part of a badge's text: the TEXT_FIT_ALT parts have their own."""
    name = (*cjk, "", "")[1 if kind == 2 else 0]
    return name if name in _CJK_FACES else ""


Part = Tuple[str, int]  # a run of a line's text, and its kind: 0 = the badge's own, 1 = a TEXT_FIT part, 2 = a TEXT_FIT_ALT part
Style = Tuple[ImageFont.FreeTypeFont, float, float]  # font, letter spacing, gap
_PART_KINDS = {TEXT_FIT: 1, TEXT_FIT_ALT: 2, TEXT_FIT_END: 0}


def _text_lines(text: str) -> List[Tuple[List[Part], bool]]:
    """The badge's lines, blank ones left out: each line's parts, and whether the break above
    the line takes the gap."""
    lines: List[Tuple[List[Part], bool]] = []
    parts: List[Part] = []
    run: List[str] = []
    kind, gapped = 0, False
    for ch in text + "\n":
        if ch not in _PART_KINDS and ch not in ("\n", TEXT_GAP_BREAK):
            run.append(ch)
            continue
        if run:
            parts.append(("".join(run), kind))
            run = []
        if ch in _PART_KINDS:
            kind = _PART_KINDS[ch]
            continue
        if "".join(part for part, _kind in parts).strip():
            lines.append((parts, gapped))
        parts, gapped = [], ch == TEXT_GAP_BREAK
    return lines or [([("".join(ch for ch in text if ch not in _PART_KINDS), 0)], False)]


def _part_starts(parts: List[Part], styles: Dict[int, Style]) -> Tuple[List[float], float]:
    """Where each of a line's parts starts, side by side in its own style, and the line's width.
    Two parts are a letter spacing apart, as their letters were in one run (a TEXT_GAP between
    them carries its own)."""
    starts, x = [], 0.0
    for at, (part, kind) in enumerate(parts):
        font, spacing, gap = styles[kind]
        if at and not parts[at - 1][0].endswith(TEXT_GAP) and not part.startswith(TEXT_GAP):
            x += styles[parts[at - 1][1]][1]
        starts.append(x)
        x += _line_width(font, part, spacing, gap)
    return starts, x


def _parts_width(parts: List[Part], styles: Dict[int, Style]) -> float:
    return _part_starts(parts, styles)[1]


def _side_room(placement: Dict[str, Any], ref_width: int, crop: int = 0) -> float:
    """How wide a badge may be, in reference px, and stay SIDE_MARGIN in from the sides where
    its alignment and offset put it. A badge on one side keeps the far side clear. With `crop`
    px of each side cut off by the server's view, both sides are measured from that cut (the
    badge's own side is pulled in to it: see _kept_in)."""
    offset = float(placement.get("horizontal_offset", 0) or 0)
    margin = SIDE_MARGIN + crop
    if placement.get("horizontal_align") in ("left", "right"):
        return ref_width - margin - (max(offset, margin) if crop else offset)
    return ref_width - 2 * (margin + abs(offset))


def _kept_in(x: float, width: float, extent: float, edge: float) -> float:
    """Where a badge `width` wide placed at `x` goes so it stays `edge` in from both sides of
    `extent`: as it is when it does, moved in when it does not, centered when it is too wide."""
    if width > extent - 2 * edge:
        return (extent - width) / 2
    return max(edge, min(x, extent - edge - width))


def _cap_band(font: ImageFont.FreeTypeFont, stroke: int) -> Tuple[int, int]:
    """Top and bottom of the font's capitals, from where it is drawn."""
    _l, top, _r, bottom = font.getbbox("H", stroke_width=stroke)
    return top, bottom


def _badge_geometry(text: str, placement: Dict[str, Any], scale: float, box: Optional[Dict[str, Any]] = None, gap: float = 0.0,
                    ref_width: int = REF_WIDTH, crop: int = 0, sizes: tuple = (), cjk: tuple = ()) -> Dict[str, Any]:
    """Everything needed to draw: the badge rect (pixels, in the target image) and each line's
    parts with the font and spot each is drawn at, so the text centers on the backdrop. With
    `box` (the badge's own box) the text sits in that box and the backdrop wraps it as a
    separate layer ("inner" = its size). `gap` is the badge's own (reference px): see
    OverlayBadge.gap. A TEXT_FIT part gets smaller until the badge stays SIDE_MARGIN in from
    the sides of an image `ref_width` reference px wide (from `crop` px in from them), and so
    does a TEXT_FIT_ALT part, each by itself. `sizes` gives those parts a text size of their
    own (reference px), `cjk` the face their Chinese, Japanese and Korean characters are drawn
    in: see OverlayBadge.sizes and OverlayBadge.cjk."""
    ss = _SUPERSAMPLE
    font_px = max(4, int(round(placement["font_size"] * scale * ss)))
    font_path = resolve_font_path(placement.get("font"))
    weight = str(placement.get("font_weight") or "")
    stroke = int(round(placement["stroke_width"] * scale * ss))
    lines = _text_lines(text)

    # A sized part's share of the badge's own text size.
    own_size = float(placement["font_size"])
    share = {kind: float(size) / own_size if size and own_size > 0 else 1.0 for kind, size in zip((1, 2), (*sizes, 0, 0))}

    def styles(px: int, spacing: float, gap_px: float, ratios: Dict[int, float]) -> Dict[int, Style]:
        """The style of a line's own text at `px`, and of its sized parts: their share of that size, times their ratio."""
        own = (_load_font(font_path, px, weight, _face(cjk, 0)), spacing, gap_px)
        out = {0: own}
        for kind in (1, 2):
            factor, face = share[kind] * ratios.get(kind, 1.0), _face(cjk, kind)
            same = factor == 1 and face == _face(cjk, 0)
            out[kind] = own if same else (_load_font(font_path, max(4, int(round(px * factor))), weight, face), spacing * factor, gap_px * factor)
        return out

    def text_width(sized: Dict[int, Style]) -> float:
        return max(_parts_width(parts, sized) for parts, _gapped in lines) + 2 * stroke

    has_box = _has_box(placement)
    if box:
        pad = box.get("padding", 0) * scale * ss
        max_w = box.get("max_width", 0) * scale * ss
        min_w = box.get("min_width", 0) * scale * ss
    else:
        pad = placement["back_padding"] * scale * ss if has_box else ss  # text only keeps a little air around the ink
        # The backdrop's widths belong to its box: with the backdrop off (or a band) they do nothing.
        max_w = placement.get("back_max_width", 0) * scale * ss if has_box else 0
        min_w = placement.get("back_min_width", 0) * scale * ss if has_box else 0
    opad = placement["back_padding"] * scale * ss

    def badge_width(text_w: float) -> float:
        if not (box or has_box):
            return text_w + 2 * ss  # text only: the badge box hugs the ink (a little air so strokes aren't clipped)
        w = max(text_w + 2 * pad, min_w)
        return max(w + 2 * opad, placement.get("back_min_width", 0) * scale * ss) if box and has_box else w

    spacing = placement["letter_spacing"] * scale * ss
    gap_px = gap * scale * ss
    full = styles(font_px, spacing, gap_px, {})
    ratios: Dict[int, float] = {}  # a sized part's kind → how much smaller it is drawn to fit
    room = _side_room(placement, ref_width, crop) * scale * ss
    for kind in (1, 2):
        mine = [parts for parts, _gapped in lines if any(k == kind for _part, k in parts)]  # the lines the kind is on
        if room <= 0 or not mine:
            continue
        measured: Dict[float, float] = {}  # those lines' width by the kind's share of its size

        def width_at(ratio: float) -> float:
            if ratio not in measured:
                sized = styles(font_px, spacing, gap_px, {**ratios, kind: ratio})
                measured[ratio] = max(_parts_width(parts, sized) for parts in mine) + 2 * stroke
            return measured[ratio]

        if badge_width(width_at(1.0)) <= room:
            continue
        # Too wide for the image: the kind's parts get smaller, the largest size that fits. When the
        # badge's own text is too wide by itself they stop at its width, and stay as they are when it is the widest.
        rest = [_parts_width([p for p in parts if not p[1]], full) for parts, _gapped in lines]
        goal = max(room, badge_width(max(rest) + 2 * stroke))
        if badge_width(width_at(1.0)) <= goal:
            continue
        # A part's width follows its size almost exactly, so the size the full-size widths
        # point to is close and a step or two settles it.
        sized = styles(font_px, spacing, gap_px, ratios)
        spare = goal - badge_width(width_at(1.0)) + width_at(1.0) - 2 * stroke  # what the widest line may take
        shares = [(spare - other) / (line_w - other)
                  for line_w, other in ((_parts_width(parts, sized), _parts_width([p for p in parts if p[1] != kind], sized)) for parts in mine) if line_w > other]
        if not shares:
            continue

        def fits(px: int) -> bool:
            return badge_width(width_at(px / font_px)) <= goal

        px = max(4, min(font_px - 1, int(font_px * min(shares))))
        while px > 4 and not fits(px):
            px -= 1
        while px < font_px - 1 and fits(px + 1):
            px += 1
        ratios[kind] = px / font_px
    laid = styles(font_px, spacing, gap_px, ratios)  # the sizes the lines are spaced by
    drawn, text_w = laid, text_width(laid)
    cap = max_w - 2 * pad - 2 * stroke  # what the text may take inside a box capped at max_w
    if max_w and text_w - 2 * stroke > cap > 0:
        # Too wide for the cap: shrink this badge's text (spacing along with it) until it fits.
        # The box keeps the nominal font's height, so a shrunken badge still lines up with the rest.
        factor = cap / (text_w - 2 * stroke)
        small_px = max(4, int(font_px * factor))
        while True:
            drawn = styles(small_px, spacing * factor, gap_px * factor, ratios)
            text_w = text_width(drawn)
            if text_w - 2 * stroke <= cap or small_px <= 4:
                break
            small_px -= 1
    # Vertical extent from a fixed cap-height reference, NOT the string's own ink box: a
    # descender (the "/" in a date, a comma, a lowercase g) would otherwise grow the box and
    # push the baseline up, so "AIRING" and "AIRING 09/05" would sit at different heights.
    # Descenders hang below a baseline that is the same for every badge. A line is as tall as
    # its tallest part's capitals; its parts share a baseline, centered in that height when the
    # text was shrunk for the cap.
    bands = [max(_cap_band(laid[kind][0], stroke)[1] - _cap_band(laid[kind][0], stroke)[0] for _part, kind in parts) for parts, _gapped in lines]
    tops = [0.0]
    for at in range(1, len(lines)):
        # Lines are LINE_GAP of the taller one's capitals apart, never closer than capital to capital.
        extra = gap * scale * ss if lines[at][1] else 0.0
        tops.append(tops[-1] + bands[at - 1] + max(0.0, LINE_GAP * max(bands[at - 1], bands[at]) + extra))
    block_h = tops[-1] + bands[-1]
    laid_out = []
    for (parts, _gapped), band, down in zip(lines, bands, tops):
        small = max(_cap_band(drawn[kind][0], stroke)[1] - _cap_band(drawn[kind][0], stroke)[0] for _part, kind in parts)
        starts, line_w = _part_starts(parts, drawn)
        # Each part: its text, font, letter spacing, gap, and where it is drawn from the line's left and top.
        laid_out.append({
            "parts": [(part, drawn[kind][0], drawn[kind][1], _gap_advance(*drawn[kind]), start, (band - small) / 2 + small - _cap_band(drawn[kind][0], stroke)[1])
                      for (part, kind), start in zip(parts, starts)],
            "w": line_w + 2 * stroke, "top": down,
        })
    w = badge_width(text_w)
    h = block_h + 2 * pad if box or has_box else block_h + 2 * ss
    inner = None
    if box:
        inner = (int(round(max(text_w + 2 * pad, min_w))), int(round(h)))
        if has_box:  # the backdrop wraps the badge's box with its own padding and width floor
            h = h + 2 * opad
    return {
        "stroke": stroke, "text_w": text_w, "w": int(round(w)), "h": int(round(h)), "ss": ss, "inner": inner,
        "lines": laid_out, "block_h": block_h,
    }


@lru_cache(maxsize=128)
def _load_image(path: str, _mtime: float) -> Image.Image:
    with Image.open(path) as img:
        return img.convert("RGBA")


_EFFECT_SS = 4  # outlines are built at 4x the image so their edges stay smooth after scaling


@lru_cache(maxsize=128)
def _outlined_image(path: str, _mtime: float, width: float, color: str, opacity: int, soft: float) -> Image.Image:
    """The image with an outline around its shape, at _EFFECT_SS x its size: the alpha is grown
    by `width` px (a blur crosses 7% about 1.48 sigma out, so that sigma grows it by `width`),
    the edge blurred by `soft` px, filled with `color` at `opacity` %, and the image laid on top."""
    img = _load_image(path, _mtime)
    ss = _EFFECT_SS
    big = img.resize((img.width * ss, img.height * ss), Image.LANCZOS)
    grown = big.getchannel("A").filter(ImageFilter.GaussianBlur(width * ss / 1.48)).point(lambda v: 255 if v > 18 else 0)
    if soft > 0:
        grown = grown.filter(ImageFilter.GaussianBlur(soft * ss))
    rgb = parse_color(color, (0, 0, 0, 255))[:3]
    halo = Image.new("RGBA", big.size, rgb + (0,))
    halo.putalpha(grown.point(lambda v: int(v * max(0, min(100, opacity)) / 100)))
    halo.alpha_composite(big)
    return halo


@lru_cache(maxsize=128)
def _joined_images(parts: Tuple[Tuple[str, float, int], ...], gap: int) -> Image.Image:
    """Several images as one line: side by side, `gap` apart, each centered on the line. A part
    is (path, mtime, the height it is drawn at); the line is built at the first image's own
    resolution and the others are scaled to their height next to it."""
    images = [_load_image(path, mtime) for path, mtime, _h in parts]
    unit = images[0].height / parts[0][2] if parts[0][2] else 1.0  # image px per drawn px
    sized = []
    for im, (_path, _mtime, drawn) in zip(images, parts):
        h = max(1, round(drawn * unit)) if drawn else im.height
        if abs(h - im.height) > 1:  # a pixel off is rounding: the image stays as it is
            im = im.convert("RGBa").resize((max(1, round(im.width * h / im.height)), h), Image.LANCZOS).convert("RGBA")
        sized.append(im)
    space = int(round(gap * unit))
    height = max(im.height for im in sized)
    line = Image.new("RGBA", (sum(im.width for im in sized) + space * (len(sized) - 1), height), (0, 0, 0, 0))
    x = 0
    for im in sized:
        line.paste(im, (x, (height - im.height) // 2))  # a plain paste keeps the edges as they are
        x += im.width + space
    return line


def image_line(parts: List[Tuple[str, int]], gap: int) -> Image.Image:
    """The line `parts` [(path, drawn height)] make, `gap` apart, at the first image's own resolution."""
    return _joined_images(tuple((path, os.stat(path).st_mtime, int(height)) for path, height in parts), int(gap))


def _image_geometry(badge: OverlayBadge, placement: Dict[str, Any], scale: float, ref_width: int = REF_WIDTH) -> Dict[str, Any]:
    """Like _badge_geometry, for an image badge: the logo (outlined when asked) at the layer's
    supersampled size, and the box around it (padding, minimum width; a maximum width scales
    the logo down for that badge only)."""
    ss = _SUPERSAMPLE
    mtime = os.stat(badge.image).st_mtime
    line_h = badge.image_height
    if badge.image_tail:  # a line of several images (no outline effect)
        parts = ((badge.image, badge.image_height), *badge.image_tail)
        native = source = image_line(list(parts), badge.image_gap)
        line_h = max(int(height) for _path, height in parts)
    else:
        native = _load_image(badge.image, mtime)
        effect = badge.image_effect or {}
        width, opacity = float(effect.get("width") or 0), int(effect.get("opacity") or 0)
        source = (_outlined_image(badge.image, mtime, width, str(effect.get("color") or "#000000"), opacity, float(effect.get("soft") or 0))
                  if width > 0 and opacity > 0 else native)
    # Sized by height (the width follows the image's shape), else by width, else its own size.
    ref_w = native.width * line_h / native.height if line_h else (badge.image_width or native.width)
    logo_w = max(1, int(round(ref_w * scale * ss)))
    has_box = _has_box(placement)
    pad = placement["back_padding"] * scale * ss if has_box else 0
    max_w = placement.get("back_max_width", 0) * scale * ss if has_box else 0  # the backdrop's cap: only with its box
    if badge.fit:  # a joined line stays on the poster: no wider than what its offset leaves on both sides
        room = (ref_width - 2 * abs(placement.get("horizontal_offset", 0))) * scale * ss
        if room > 0:
            max_w = min(max_w, room) if max_w else room
    if max_w and logo_w + 2 * pad > max_w and max_w - 2 * pad > 0:
        logo_w = max(1, int(round(max_w - 2 * pad)))  # too wide for the cap: this logo shrinks
    logo_h = max(1, int(round(native.height * (logo_w / native.width))))
    logo = source if source.size == (logo_w, logo_h) else source.resize((logo_w, logo_h), Image.LANCZOS)
    w = max(logo_w + 2 * pad, placement.get("back_min_width", 0) * scale * ss) if has_box else logo_w
    h = logo_h + 2 * pad
    return {"logo": logo, "logo_w": logo_w, "logo_h": logo_h, "w": int(round(w)), "h": int(round(h)), "ss": ss}


@lru_cache(maxsize=256)
def _sized_image(path: str, _mtime: float, size: Tuple[int, int]) -> Image.Image:
    """The image at `size`, scaled premultiplied so a see-through edge gets no dark fringe."""
    img = _load_image(path, _mtime)
    return img if img.size == size else img.convert("RGBa").resize(size, Image.LANCZOS).convert("RGBA")


def _cells_geometry(badge: OverlayBadge, placement: Dict[str, Any], scale: float) -> Dict[str, Any]:
    """A badge of cells (see OverlayBadge.cells): every cell a box of one size, its image drawn
    `image_height` tall with its text beside it, the boxes `spacing` apart down a column or
    along a row. The box is the backdrop's: its padding goes around the image and the text,
    its minimum width is each box's, and text too wide for its maximum gets smaller in every box."""
    ss = _SUPERSAMPLE
    unit = scale * ss
    style = badge.cell_style or {}
    has_box = _has_box(placement)
    pad = placement["back_padding"] * unit if has_box else 0
    min_w = placement.get("back_min_width", 0) * unit if has_box else 0
    max_w = placement.get("back_max_width", 0) * unit if has_box else 0
    gap = float(style.get("gap") or 0) * unit
    image_h = max(1, int(round(float(style.get("image_height") or 0) * unit)))
    images: List[Optional[Image.Image]] = []
    for path, _text in badge.cells:
        if not path:
            images.append(None)
            continue
        mtime = os.stat(path).st_mtime
        native = _load_image(path, mtime)
        images.append(_sized_image(path, mtime, (max(1, round(native.width * image_h / native.height)), image_h)))
    texts = [str(text or "") for _path, text in badge.cells]
    font_path = resolve_font_path(placement.get("font"))
    weight = str(placement.get("font_weight") or "")
    font_px = max(4, int(round(placement["font_size"] * unit)))
    stroke = int(round(placement["stroke_width"] * unit))
    spacing = placement["letter_spacing"] * unit

    def measured(px: int) -> Tuple[ImageFont.FreeTypeFont, float, List[float]]:
        font = _load_font(font_path, px, weight, _face(badge.cjk, 0))
        letter = spacing * px / font_px
        return font, letter, [_text_width(font, text, letter) + 2 * stroke if text else 0.0 for text in texts]

    def held(widths: List[float], after: float) -> float:
        """What the widest cell holds across: its image, its text a gap from it, and `after` px of room past the text."""
        return max((text_w + 2 * after) if image is None else image.width + (gap + text_w + after if text_w else 0)
                   for text_w, image in zip(widths, images))

    def box_width(widths: List[float]) -> float:
        """In a box the text keeps a gap's room after it. It gives most of that up where the box then stays at its minimum width."""
        if not has_box:
            return held(widths, 0)
        return min_w if held(widths, gap / 5) + 2 * pad <= min_w else held(widths, gap) + 2 * pad

    font, letter, widths = measured(font_px)
    if max_w and box_width(widths) > max_w and max(widths) > 0:
        # Too wide for the cap: the text gets smaller in every box, so the boxes stay alike.
        spare = max(widths) - (box_width(widths) - max_w)
        px = max(4, min(font_px - 1, int(font_px * spare / max(widths)))) if spare > 0 else 4
        font, letter, widths = measured(px)
        while px > 4 and box_width(widths) > max_w:
            px -= 1
            font, letter, widths = measured(px)
    # The box is as tall as the image, or as the nominal font's capitals when those are taller.
    nominal = _cap_band(_load_font(font_path, font_px, weight), stroke)
    tall = max([image.height for image in images if image is not None] + ([nominal[1] - nominal[0]] if any(texts) else []) + [1])
    box_w, box_h = int(round(box_width(widths))), int(round(tall + 2 * pad))
    cap_top, cap_bottom = _cap_band(font, stroke)
    text_y = (box_h - (cap_bottom - cap_top)) / 2 - cap_top  # the capitals sit in the middle of the box
    image_right = style.get("image_side") == "right"
    cells = []
    for image, text, text_w in zip(images, texts, widths):
        if image is None:
            image_x, text_x = 0.0, (box_w - text_w) / 2
        elif image_right:
            image_x = box_w - pad - image.width
            text_x = image_x - gap - text_w
        else:
            image_x = pad
            text_x = pad + image.width + gap
        cells.append({"image": image, "image_at": (int(round(image_x)), (box_h - image.height) // 2 if image is not None else 0),
                      "text": text, "text_at": (text_x + stroke, text_y)})
    step = int(round(float(style.get("spacing") or 0) * unit))
    count = len(cells)
    across = bool(style.get("across"))
    spots = [((box_w + step) * at, 0) if across else (0, (box_h + step) * at) for at in range(count)]
    return {
        "w": (box_w + step) * count - step if across else box_w, "h": box_h if across else (box_h + step) * count - step,
        "ss": ss, "stroke": stroke, "cell": (box_w, box_h), "spots": spots, "cells": cells, "font": font, "letter": letter,
    }


def _paint_boxes(layer: Image.Image, boxes: List[Tuple[int, int, int, int]], merged: Dict[str, Any], unit: float, reach: int) -> None:
    """The backdrop's box at each of `boxes` (left, top, right, bottom in the layer): flat,
    fading along its angle, or solid and glowing `reach` px past its edges, with its outline."""
    gradient = merged.get("back_style") == "gradient"
    glow = gradient and merged.get("gradient_mode") == "center"
    line_w = int(round(merged["back_line_width"] * unit))
    back = parse_color(merged["back_color"])
    line = parse_color(merged["back_line_color"])
    sized = [(box, box[2] - box[0] + 1, box[3] - box[1] + 1) for box in boxes]
    radii = [min(int(round(merged["back_radius"] * unit)), min(w, h) // 2) for _box, w, h in sized]
    if glow:
        # One mask for every box: where two glows meet they do not add up to a darker seam.
        mask = Image.new("L", layer.size, 0)
        for box, radius in zip(boxes, radii):
            mask = ImageChops.lighter(mask, _glow_mask(layer.size, box, radius, reach))
        fill = Image.new("RGBA", layer.size, _fade_color(merged))
        fill.putalpha(ImageChops.multiply(fill.getchannel("A"), mask))
        layer.alpha_composite(fill, (0, 0))
    draw = ImageDraw.Draw(layer)
    for (box, w, h), radius in zip(sized, radii):
        if gradient and not glow:
            # The box takes the fade instead of its flat color (outline drawn after).
            mask = Image.new("L", (w, h), 0)
            ImageDraw.Draw(mask).rounded_rectangle((0, 0, w - 1, h - 1), radius=radius, fill=255)
            fill = _fade_layer(w, h, _fade_color(merged), merged["gradient_angle"])
            fill.putalpha(ImageChops.multiply(fill.getchannel("A"), mask))
            layer.alpha_composite(fill, (box[0], box[1]))
        if (back[3] > 0 and not gradient) or (line_w > 0 and line[3] > 0):
            draw.rounded_rectangle(
                box, radius=radius,
                fill=back if back[3] > 0 and not gradient else None,
                outline=line if line_w > 0 and line[3] > 0 else None,
                width=line_w if line_w > 0 else 0,
            )


def _paste_clipped(canvas: Image.Image, layer: Image.Image, lx: int, ly: int) -> None:
    """Alpha-paste `layer` with its top-left at (lx, ly), clipped to the canvas (a badge
    dragged past an edge is partially visible, never an error)."""
    src_left, src_top = max(0, -lx), max(0, -ly)
    dst_left, dst_top = max(0, lx), max(0, ly)
    vis_w = min(layer.width - src_left, canvas.width - dst_left)
    vis_h = min(layer.height - src_top, canvas.height - dst_top)
    if vis_w > 0 and vis_h > 0:
        visible = layer.crop((src_left, src_top, src_left + vis_w, src_top + vis_h))
        canvas.paste(visible, (dst_left, dst_top), visible)


def _anchor(align: str, offset: float, size: float, extent: float) -> float:
    if align in ("left", "top"):
        return offset
    if align in ("right", "bottom"):
        return extent - size - offset
    return (extent - size) / 2 + offset


def measure_badge(badge: OverlayBadge, placement: Dict[str, Any]) -> Rect:
    """The badge rect in 1000x1500 reference space (what the page's drag handle covers)."""
    merged = {**placement, **(badge.placement_overrides or {})}
    if badge.cells:
        geo = _cells_geometry(badge, merged, 1.0)
    else:
        geo = _image_geometry(badge, merged, 1.0) if badge.image else _badge_geometry(badge.text, merged, 1.0, badge.box, badge.gap, sizes=badge.sizes, cjk=badge.cjk)
    w = geo["w"] / geo["ss"]
    h = geo["h"] / geo["ss"]
    x = _anchor(merged["horizontal_align"], merged["horizontal_offset"], w, REF_WIDTH)
    y = _anchor(merged["vertical_align"], merged["vertical_offset"], h, REF_HEIGHT)
    return (int(round(x)), int(round(y)), int(round(w)), int(round(h)))


def _merged_placement(badge: OverlayBadge, placement: Dict[str, Any]) -> Dict[str, Any]:
    merged = dict(placement)
    merged.update(badge.placement_overrides or {})
    return merged


def wants_band(merged: Dict[str, Any]) -> bool:
    return bool(merged.get("back_enabled", True)) and merged.get("back_style") == "band"


def join_lines(layers: List[Tuple[str, OverlayBadge, Dict[str, Any]]]) -> List[Tuple[str, OverlayBadge, Dict[str, Any]]]:
    """`layers` is (type key, badge, placement) per badge of one poster. A badge that joins
    another type's line (`joins`) is drawn at the end of that type's badge, after its dot, at
    its height, and gives up its own layer: the line keeps the host's placement. Without a
    line of that type on the poster the badge stays where it is."""
    out = list(layers)
    for key, badge, _placement in layers:
        at = next((i for i, (k, host, _p) in enumerate(out) if k == badge.joins and k != key and host.line and host.image), None)
        if at is None or not badge.image or badge.image_tail:
            continue
        host_key, host, host_placement = out[at]
        line = host.line
        dot = (tuple(line["dot"]),) if line.get("dot") else ()
        joined = replace(
            host, text=f"{host.text} · {badge.text}", fit=True, image_gap=int(line["gap"]),
            image_tail=(*host.image_tail, *dot, (badge.image, int(line["height"]))),
            image_stamp=f"{host.image_stamp}+{badge.image_stamp}",
        )
        out[at] = (host_key, joined, host_placement)
        out = [entry for entry in out if entry[1] is not badge]
    return out


def draws_band(layers: List[Tuple[OverlayBadge, Dict[str, Any]]]) -> bool:
    """Does one of these badges ask for the edge band?"""
    return any(wants_band(_merged_placement(badge, placement)) for badge, placement in layers)


def render_badges(image: Image.Image, layers: List[Tuple[OverlayBadge, Dict[str, Any]]], ref_width: int = REF_WIDTH,
                  border: Shape = NO_SHAPE, *, in_place: bool = False) -> Tuple[Image.Image, List[Rect]]:
    """Composite several badges (one per overlay type, in order) onto a copy of `image`, or onto
    `image` itself with `in_place`, for a caller that has no further use for it.
    The edge band is painted once per edge for the whole poster, even when more than one overlay
    asks for it: the most opaque one wins (the taller one on a tie, then the first), so two
    banded overlays do not stack into a darker top. `ref_width` is the width the placements
    are measured against. `border` is the poster's rounded border (see poster_borders.Shape):
    the band stays inside it and follows its corners. Returns (image, one rect per badge)."""
    merged = [_merged_placement(badge, placement) for badge, placement in layers]
    canvas = image if in_place and image.mode == "RGB" else image.convert("RGB")
    scale = canvas.width / ref_width
    for edge in ("top", "bottom"):
        bands = [m for m in merged if wants_band(m) and _band_edge(m) == edge]
        if bands:
            _paste_band(canvas, max(bands, key=lambda m: (_fade_color(m)[3], m.get("gradient_band_height", 0), -bands.index(m))), scale, border)
    rects: List[Rect] = []
    for (badge, _placement), m in zip(layers, merged):
        canvas, rect = render_badge(canvas, badge, m, band=False, ref_width=ref_width, in_place=True)  # the one canvas takes every badge
        rects.append(rect)
    return canvas, rects


def _ink_overflow(badge: OverlayBadge, geo: Dict[str, Any]) -> Tuple[int, int]:
    """Rows the text's ink reaches above and below the badge's own height (a "g" or a symbol in
    a badge without a backdrop), in whole output pixels: the layer grows by that much on that
    side so none is cut off."""
    if badge.image or badge.cells or not badge.text:
        return 0, 0
    first = _line_ink(geo["lines"][0], geo["stroke"])
    last = _line_ink(geo["lines"][-1], geo["stroke"])
    if first is None or last is None:
        return 0, 0
    ss = geo["ss"]
    room = (geo["h"] - geo["block_h"]) / 2  # what the badge leaves above and below its capitals
    above = -first[0] - room
    below = last[1] - geo["block_h"] - room
    return (ss * math.ceil(above / ss) if above > 0 else 0, ss * math.ceil(below / ss) if below > 0 else 0)


def _line_ink(line: Dict[str, Any], stroke: int) -> Optional[Tuple[float, float]]:
    """Top and bottom of a laid-out line's ink, from the top of the badge's lines; None = no ink."""
    rows = []
    for part, font, _spacing, _gap, _across, down in line["parts"]:
        span = _ink_span(part.replace(TEXT_GAP, " "), font, stroke)
        if span:
            rows.append((line["top"] + down + span[0], line["top"] + down + span[1]))
    return (min(top for top, _ in rows), max(bottom for _, bottom in rows)) if rows else None


def render_badge(image: Image.Image, badge: OverlayBadge, placement: Dict[str, Any], band: bool = True, ref_width: int = REF_WIDTH,
                 *, in_place: bool = False) -> Tuple[Image.Image, Rect]:
    """Composite one badge onto a copy of `image`, or onto `image` itself with `in_place`.
    Returns (image, rect in reference space).
    `band=False` leaves the edge band to the caller (render_badges paints it once per poster)."""
    merged = _merged_placement(badge, placement)
    if badge.back_color:
        merged["back_color"] = badge.back_color
    if badge.font_color:
        merged["font_color"] = badge.font_color

    scale = image.width / ref_width
    # An image badge (a logo) takes the same backdrop as text: a box, a fading box or the band.
    if badge.cells:
        geo = _cells_geometry(badge, merged, scale)
    else:
        geo = _image_geometry(badge, merged, scale, ref_width) if badge.image else _badge_geometry(badge.text, merged, scale, badge.box, badge.gap, ref_width, badge.side_crop, badge.sizes, badge.cjk)
    ss = geo["ss"]
    w, h = geo["w"], geo["h"]
    if w <= 0 or h <= 0:
        return image, (0, 0, 0, 0)

    has_box = _has_box(merged)
    box_gradient = has_box and merged.get("back_style") == "gradient"
    glow = box_gradient and merged.get("gradient_mode") == "center"
    # A glowing box needs room around it: the layer grows by the glow's reach on every side,
    # while the reported rect (and the anchor) stay the box itself.
    m = int(round(merged.get("gradient_spread", 0) * scale * ss)) if glow else 0
    # Ink past the badge's height gets rows of its own on that side, for the same reason
    over_top, over_bottom = _ink_overflow(badge, geo)
    mt, mb = max(m, over_top), max(m, over_bottom)
    layer = Image.new("RGBA", (w + 2 * m, h + mt + mb), (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)
    if has_box:
        # One box behind the badge, or one behind each of its cells.
        spots, (cell_w, cell_h) = (geo["spots"], geo["cell"]) if badge.cells else ([(0, 0)], (w, h))
        _paint_boxes(layer, [(m + cx, mt + cy, m + cx + cell_w - 1, mt + cy + cell_h - 1) for cx, cy in spots], merged, scale * ss, m)
    if badge.box and geo.get("inner"):
        # The badge's own box, centered inside the backdrop (or alone when the backdrop is off).
        iw, ih = geo["inner"]
        ix, iy = m + (w - iw) // 2, mt + (h - ih) // 2
        ifill = parse_color(badge.box.get("fill"))
        iline = parse_color(badge.box.get("line_color"))
        iline_w = int(round(float(badge.box.get("line_width") or 0) * scale * ss))
        iradius = min(int(round(float(badge.box.get("radius") or 0) * scale * ss)), min(iw, ih) // 2)
        if ifill[3] > 0 or (iline_w > 0 and iline[3] > 0):
            draw.rounded_rectangle(
                (ix, iy, ix + iw - 1, iy + ih - 1), radius=iradius,
                fill=ifill if ifill[3] > 0 else None,
                outline=iline if iline_w > 0 and iline[3] > 0 else None,
                width=iline_w if iline_w > 0 else 0,
            )
    if badge.cells:
        fill = parse_color(merged["font_color"], (255, 255, 255, 255))
        stroke_fill = parse_color(merged["stroke_color"], (0, 0, 0, 255))
        for (cx, cy), cell in zip(geo["spots"], geo["cells"]):
            if cell["image"] is not None:
                layer.alpha_composite(cell["image"], (m + cx + cell["image_at"][0], mt + cy + cell["image_at"][1]))
            if cell["text"]:
                _draw_spaced(draw, m + cx + cell["text_at"][0], mt + cy + cell["text_at"][1], cell["text"], geo["font"], geo["letter"], fill, geo["stroke"], stroke_fill)
    elif badge.image:
        layer.alpha_composite(geo["logo"], (m + (w - geo["logo_w"]) // 2, mt + (h - geo["logo_h"]) // 2))
    elif badge.text:
        # Stacked lines share the block's edge on the side the badge is anchored to (centered otherwise).
        lean = {"left": 0.0, "right": 1.0}.get(str(merged.get("horizontal_align")), 0.5)
        left = m + (w - geo["text_w"]) / 2 + geo["stroke"]
        top = mt + (h - geo["block_h"]) / 2
        fill = parse_color(merged["font_color"], (255, 255, 255, 255))
        stroke_fill = parse_color(merged["stroke_color"], (0, 0, 0, 255))
        for line in geo["lines"]:
            start = left + (geo["text_w"] - line["w"]) * lean
            for part, font, spacing, gap, across, down in line["parts"]:
                x = start + across
                for piece in part.split(TEXT_GAP):
                    _draw_spaced(draw, x, top + line["top"] + down, piece, font, spacing, fill, geo["stroke"], stroke_fill)
                    x += _text_width(font, piece, spacing) + gap
    out_w, out_h, out_m, out_mt, out_mb = max(1, w // ss), max(1, h // ss), m // ss, mt // ss, mb // ss
    layer = layer.resize((out_w + 2 * out_m, out_h + out_mt + out_mb), Image.LANCZOS)

    x = _anchor(merged["horizontal_align"], merged["horizontal_offset"] * scale, out_w, image.width)
    if badge.side_crop:  # the server shows the image's middle only: the badge goes inside that
        x = _kept_in(x, out_w, image.width, (badge.side_crop + SIDE_MARGIN) * scale)
    y = _anchor(merged["vertical_align"], merged["vertical_offset"] * scale, out_h, image.height)
    x, y = int(round(x)), int(round(y))

    canvas = image if in_place and image.mode == "RGB" else image.convert("RGB")
    if band and wants_band(merged):
        _paste_band(canvas, merged, scale)
    _paste_clipped(canvas, layer, x - out_m, y - out_mt)  # where the (possibly glow-padded) layer lands
    rect = (int(round(x / scale)), int(round(y / scale)), int(round(out_w / scale)), int(round(out_h / scale)))
    return canvas, rect
