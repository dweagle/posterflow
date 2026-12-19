"""A badged picture is drawn on one canvas: the decoded picture itself, with no copy of it per step."""

import io

from PIL import Image

from services.overlays.base import CANVAS_CARD, CANVAS_POSTER, OverlayBadge, normalize_placement
from services.overlays.registry import get_type
from services.overlays.render import render_badge, render_badges
from services.overlays.server import ServerOverlayEngine

BAND = {"back_style": "band", "gradient_band_height": 300}
BOXED = {"vertical_align": "bottom", "horizontal_align": "right", "horizontal_offset": 40}
GLOW = {"vertical_align": "center", "back_style": "gradient", "gradient_mode": "center"}


def _picture(size=(1000, 1500)) -> Image.Image:
    """Not one flat color: a badge laid on the wrong pixels shows."""
    return Image.merge("RGB", [Image.linear_gradient("L").resize(size).rotate(turn) for turn in (0, 180, 0)])


def _jpeg(size=(1000, 1500)) -> bytes:
    buf = io.BytesIO()
    _picture(size).save(buf, format="JPEG", quality=95)
    return buf.getvalue()


def _layers():
    return [(OverlayBadge(key=key, text=text), normalize_placement(look)) for key, text, look in (("a", "4K", BAND), ("b", "HDR", BOXED), ("c", "TOP 10", GLOW))]


def _whole_copies(monkeypatch, size) -> list:
    """Every copy made of a picture of `size` from here on."""
    made = []
    copy = Image.Image.copy

    def counted(self):
        if self.size == size:
            made.append(self.mode)
        return copy(self)

    monkeypatch.setattr(Image.Image, "copy", counted)
    return made


def test_a_poster_is_badged_without_a_second_copy_of_the_picture(monkeypatch, tmp_path):
    info = get_type("episode_info")
    resolved = [(info, badge, look) for badge, look in _layers()]
    path, raw = tmp_path / "poster.jpg", _jpeg()
    path.write_bytes(raw)
    before = ServerOverlayEngine._compose_bytes(str(path), resolved, CANVAS_POSTER)
    made = _whole_copies(monkeypatch, (1000, 1500))
    assert ServerOverlayEngine._compose_bytes(str(path), resolved, CANVAS_POSTER) == before  # counting changes nothing
    assert ServerOverlayEngine._compose_bytes(raw, resolved, CANVAS_POSTER) == before        # the server's own poster, as bytes
    assert made == []
    assert path.read_bytes() == raw  # the file on disk is only read


def test_a_card_is_badged_without_a_second_copy_of_the_picture(monkeypatch):
    info = get_type("episode_info")
    resolved = [(info, OverlayBadge(key="e", text="S01E01"), info.card_placement())]
    raw = _jpeg((1920, 1080))
    made = _whole_copies(monkeypatch, (1920, 1080))
    data, _sha = ServerOverlayEngine._compose_bytes(raw, resolved, CANVAS_CARD)
    with Image.open(io.BytesIO(data)) as img:
        assert img.size == (1920, 1080)
    assert made == []


def test_a_picture_that_is_not_rgb_is_still_badged():
    buf = io.BytesIO()
    _picture().convert("L").save(buf, format="JPEG")
    info = get_type("episode_info")
    data, _sha = ServerOverlayEngine._compose_bytes(buf.getvalue(), [(info, badge, look) for badge, look in _layers()], CANVAS_POSTER)
    with Image.open(io.BytesIO(data)) as img:
        assert img.mode == "RGB" and img.size == (1000, 1500)


def test_badges_drawn_on_the_picture_itself_match_those_drawn_on_a_copy():
    given, mine = _picture(), _picture()
    on_copy, rects = render_badges(given, _layers())
    assert on_copy is not given and given.tobytes() == _picture().tobytes()  # by default the picture handed in is left alone
    on_itself, same_rects = render_badges(mine, _layers(), in_place=True)
    assert on_itself is mine and same_rects == rects
    assert on_itself.tobytes() == on_copy.tobytes() != given.tobytes()


def test_one_badge_is_drawn_on_a_copy_unless_told_otherwise():
    given = _picture()
    badge, look = _layers()[1]
    out, rect = render_badge(given, badge, look)
    assert out is not given and given.tobytes() == _picture().tobytes()
    itself, same_rect = render_badge(given, badge, look, in_place=True)
    assert itself is given and same_rect == rect and itself.tobytes() == out.tobytes()


def test_a_picture_in_another_mode_is_never_drawn_on_itself():
    given = _picture().convert("RGBA")
    out, _rects = render_badges(given, _layers(), in_place=True)
    assert out is not given and out.mode == "RGB" and given.tobytes() == _picture().convert("RGBA").tobytes()
