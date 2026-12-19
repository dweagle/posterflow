"""A dashboard thumbnail is made from a JPEG decoded small, not from the whole picture."""

import io

import pytest
from PIL import Image, ImageChops, ImageDraw, ImageStat

from api import stats


@pytest.fixture(autouse=True)
def _own_cache(tmp_path, monkeypatch):
    monkeypatch.setattr(stats.app_settings, "config_dir", tmp_path / "config")
    monkeypatch.setattr(stats, "_next_thumb_sweep", float("inf"))


def _picture(size, mode="RGB") -> Image.Image:
    """A gradient with hard-edged shapes on it: a poor downscale shows."""
    img = Image.merge("RGB", [Image.linear_gradient("L").resize(size).rotate(turn) for turn in (0, 180, 0)])
    draw = ImageDraw.Draw(img)
    for at in range(0, size[0], max(8, size[0] // 12)):
        draw.rectangle((at, 0, at + size[0] // 30, size[1] // 2), fill=(250, 240, 20))
    return img if mode == "RGB" else img.convert(mode)


def _file(tmp_path, size, name="poster.jpg", mode="RGB"):
    path = tmp_path / name
    _picture(size, mode).save(path, quality=95) if name.endswith(".jpg") else _picture(size, mode).save(path)
    return path


def _sizes_worked_on(monkeypatch) -> list:
    """The size of every picture copied or resized from here on."""
    seen = []
    for name in ("copy", "resize"):
        real = getattr(Image.Image, name)

        def counted(self, *args, _real=real, **kwargs):
            seen.append(self.size)
            return _real(self, *args, **kwargs)

        monkeypatch.setattr(Image.Image, name, counted)
    return seen


def test_a_large_jpeg_is_never_held_whole(tmp_path, monkeypatch):
    path = _file(tmp_path, (3840, 2160))
    seen = _sizes_worked_on(monkeypatch)
    with Image.open(stats._thumbnail_for("big", path, 320)) as thumb:
        assert thumb.size == (320, 180) and thumb.format == "JPEG"
    assert seen == [(960, 540)]  # decoded at a quarter, resized once, never copied


def test_a_poster_is_not_copied_before_it_is_resized(tmp_path, monkeypatch):
    path = _file(tmp_path, (1000, 1500))
    seen = _sizes_worked_on(monkeypatch)
    stats._thumbnail_for("poster", path, 320)
    assert seen == [(1000, 1500)]  # under four times the thumbnail: decoded whole, resized once


@pytest.mark.parametrize("source, width, expected", [
    ((1000, 1500), 320, (320, 480)),
    ((1001, 1501), 320, (320, 480)),
    ((1281, 721), 320, (320, 180)),    # decoded at half this is 641x361: the thumbnail keeps the height a whole decode gave
    ((3840, 2160), 320, (320, 180)),
    ((1000, 1500), 1000, (1000, 1500)),
    ((200, 300), 320, (200, 300)),     # never enlarged
])
def test_a_thumbnail_has_the_size_a_whole_decode_gave(tmp_path, source, width, expected):
    with Image.open(stats._thumbnail_for("sized", _file(tmp_path, source), width)) as thumb:
        assert thumb.size == expected


def _from_the_whole_picture(path, size) -> Image.Image:
    """The thumbnail as a whole decode gives it, through the same JPEG save."""
    buf = io.BytesIO()
    with Image.open(path) as whole:
        whole.convert("RGB").resize(size, Image.LANCZOS).save(buf, "JPEG", quality=85)
    return Image.open(buf).convert("RGB")


def test_a_posters_thumbnail_is_the_very_one_a_whole_decode_gives(tmp_path):
    path = _file(tmp_path, (1000, 1500))
    with Image.open(stats._thumbnail_for("same", path, 320)) as thumb:
        assert thumb.convert("RGB").tobytes() == _from_the_whole_picture(path, (320, 480)).tobytes()


def test_a_large_pictures_thumbnail_looks_like_the_one_a_whole_decode_gives(tmp_path):
    path = _file(tmp_path, (3840, 2160))
    with Image.open(stats._thumbnail_for("look", path, 320)) as thumb:
        apart = ImageStat.Stat(ImageChops.difference(thumb.convert("RGB"), _from_the_whole_picture(path, (320, 180)))).mean
    assert max(apart) < 2  # of 255, on a picture full of hard edges


def test_a_grey_jpeg_and_a_palette_png_still_come_out_as_color_jpegs(tmp_path):
    for name, mode in (("grey.jpg", "L"), ("palette.png", "P")):
        with Image.open(stats._thumbnail_for(name[:4], _file(tmp_path, (800, 1200), name, mode), 320)) as thumb:
            assert (thumb.mode, thumb.format, thumb.size) == ("RGB", "JPEG", (320, 480))


def test_a_picture_with_transparency_stays_a_png(tmp_path):
    with Image.open(stats._thumbnail_for("logo", _file(tmp_path, (800, 310), "logo.png", "RGBA"), 320)) as thumb:
        assert (thumb.mode, thumb.format, thumb.size) == ("RGBA", "PNG", (320, 124))
