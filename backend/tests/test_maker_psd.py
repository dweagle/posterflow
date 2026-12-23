"""The maker tools' PSD builder: the layers it makes, the fix for Photoshop's newer smart objects, and the placement
formula the editor panels mirror."""
import importlib.util as _importlib_util
from io import BytesIO

import pytest
from PIL import Image

from services.maker_psd import (
    _measure_logo_density,
    _place_backdrop,
    _place_logo,
    _place_poster,
    build_psd,
    compute_logo_geometry,
    compute_poster_fit_geometry,
    find_bottom_guide_y,
)


# ---------------------------------------------------------------------------
# build_psd — layer names
# ---------------------------------------------------------------------------


def _png_bytes(color, size, mode="RGB"):
    buf = BytesIO()
    Image.new(mode, size, color).save(buf, "PNG")
    return buf.getvalue()


def test_build_psd_non_macroman_title_saves_and_keeps_unicode_name():
    # Regression: psd-tools writes the legacy layer-name field as macroman, and
    # PixelLayer.frompil bypasses the library's macroman guard. A title with a
    # non-macroman glyph (★ U+2605, an em dash, CJK) crashed psd.save() with
    # "'charmap' codec can't encode character". Re-assigning name via the setter
    # keeps the real title as the Unicode layer name that editors display.
    from psd_tools import PSDImage

    data = build_psd(
        [_png_bytes((120, 30, 40), (300, 450))],
        [_png_bytes((255, 255, 255, 200), (200, 80), mode="RGBA")],
        backdrop_bytes_list=[_png_bytes((0, 0, 80), (800, 450))],
        canvas_w=1000,
        canvas_h=1500,
        title="Classic★Stars",
        year="2025",
    )
    assert data  # would have raised UnicodeEncodeError before the fix

    names = [layer.name for layer in PSDImage.open(BytesIO(data)).descendants()]
    assert any("Classic★Stars (2025)" in name for name in names)


# ---------------------------------------------------------------------------
# Helpers for PSD tests
# ---------------------------------------------------------------------------


def _make_jpeg_bytes(w: int = 20, h: int = 30) -> bytes:
    """Return a minimal JPEG as raw bytes (no file I/O)."""
    img = Image.new("RGB", (w, h), color=(120, 60, 200))
    buf = BytesIO()
    img.save(buf, format="JPEG")
    return buf.getvalue()


def _make_png_bytes_rgba(w: int = 20, h: int = 20) -> bytes:
    """Return a minimal RGBA PNG as raw bytes."""
    img = Image.new("RGBA", (w, h), color=(255, 255, 255, 200))
    buf = BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


# ---------------------------------------------------------------------------
# build_psd (unit tests — no mocking, real PIL/psd_tools)
# ---------------------------------------------------------------------------

_psd_tools_missing = pytest.mark.skipif(
    _importlib_util.find_spec("psd_tools") is None,
    reason="psd-tools not installed",
)


@_psd_tools_missing
def test_build_psd_scratch_mode_returns_bytes():
    poster = _make_jpeg_bytes(20, 30)
    result = build_psd([poster], logo_bytes_list=[])
    assert isinstance(result, bytes)
    assert len(result) > 0



@_psd_tools_missing
def test_build_psd_scratch_mode_with_logo_returns_bytes():
    poster = _make_jpeg_bytes(20, 30)
    logo = _make_png_bytes_rgba(40, 10)
    result = build_psd([poster], logo_bytes_list=[logo], title="Test Show", year="2026")
    assert isinstance(result, bytes)
    assert len(result) > 0



@_psd_tools_missing
def test_build_psd_multiple_posters_returns_bytes():
    posters = [_make_jpeg_bytes(20, 30) for _ in range(3)]
    result = build_psd(posters, logo_bytes_list=[], title="Multi Poster")
    assert isinstance(result, bytes)
    assert len(result) > 0



@_psd_tools_missing
def test_build_psd_with_backdrop_returns_bytes():
    poster = _make_jpeg_bytes(20, 30)
    backdrop = _make_jpeg_bytes(40, 20)
    result = build_psd([poster], logo_bytes_list=[], backdrop_bytes_list=[backdrop], title="With Backdrop")
    assert isinstance(result, bytes)
    assert len(result) > 0



@_psd_tools_missing
def test_build_psd_no_poster_only_logo_returns_bytes():
    logo = _make_png_bytes_rgba(40, 10)
    result = build_psd([], logo_bytes_list=[logo], title="Logo Only")
    assert isinstance(result, bytes)
    assert len(result) > 0


@_psd_tools_missing
def test_build_psd_poster_layer_names_tag_each_injected_layer():
    """Per-poster tag names (aligned to poster order) name each injected layer for the plugin's batch
    convention; an empty entry / no names fall back to the title-based name."""
    from io import BytesIO
    from pathlib import Path
    from psd_tools import PSDImage
    import services.maker_psd as _mt

    template = Path(_mt.__file__).parent.parent / "assets" / "default_template.psd"
    if not template.exists():
        pytest.skip("bundled default template missing")
    p1, p2 = _make_jpeg_bytes(20, 30), _make_jpeg_bytes(20, 30)

    def poster_group_names(psd_bytes: bytes) -> list[str]:
        grp = PSDImage.open(BytesIO(psd_bytes)).find("POSTER")
        return [layer.name for layer in grp] if grp is not None else []

    # Two tagged posters → each layer gets its own convention name.
    both = poster_group_names(build_psd([p1, p2], logo_bytes_list=[], template_path=template,
                                         title="Test Show", year="2026", poster_layer_names=["s1", "s0"]))
    assert "s1" in both and "s0" in both

    # Mixed: tagged poster keeps its name; the untagged one falls back to the title-based name.
    mixed = poster_group_names(build_psd([p1, p2], logo_bytes_list=[], template_path=template,
                                          title="Test Show", year="2026", poster_layer_names=["s1", ""]))
    assert "s1" in mixed
    assert any(n.startswith("Test Show (2026)") for n in mixed)

    # No names → title-based, nothing tagged.
    none = poster_group_names(build_psd([p1], logo_bytes_list=[], template_path=template,
                                         title="Test Show", year="2026"))
    assert "s1" not in none
    assert "Test Show (2026)" in none


@_psd_tools_missing
def test_build_psd_backdrop_layer_names_tag_the_backdrop_layer():
    """A tagged backdrop keeps the backdrop fit but its layer is named per the convention (batch-visible);
    untagged backdrops keep the '… - Backdrop' name."""
    from io import BytesIO
    from pathlib import Path
    from psd_tools import PSDImage
    import services.maker_psd as _mt

    template = Path(_mt.__file__).parent.parent / "assets" / "default_template.psd"
    if not template.exists():
        pytest.skip("bundled default template missing")
    backdrop = _make_jpeg_bytes(40, 20)  # landscape

    def poster_group_names(psd_bytes: bytes) -> list[str]:
        grp = PSDImage.open(BytesIO(psd_bytes)).find("POSTER")
        return [layer.name for layer in grp] if grp is not None else []

    tagged = poster_group_names(build_psd([], logo_bytes_list=[], backdrop_bytes_list=[backdrop],
                                           template_path=template, title="Test Show", year="2026",
                                           backdrop_layer_names=["s1"]))
    assert "s1" in tagged

    untagged = poster_group_names(build_psd([], logo_bytes_list=[], backdrop_bytes_list=[backdrop],
                                             template_path=template, title="Test Show", year="2026"))
    assert "s1" not in untagged
    assert any(n.startswith("Test Show (2026) - Backdrop") for n in untagged)


@_psd_tools_missing
def test_downgrade_v8_linked_layers_saves_self_consistent_v7_entries():
    """Photoshop 2024+ writes liFD version-8 smart-object entries whose trailing contentID
    descriptor psd-tools drops on save while keeping version=8 — Photoshop then refuses the
    exported file. The downgrade helper must rewrite them as self-consistent v7 entries."""
    from io import BytesIO
    from PIL import Image as PILImage
    from psd_tools import PSDImage
    from psd_tools.api.layers import PixelLayer
    from psd_tools.constants import LinkedLayerType, Tag
    from psd_tools.psd.linked_layer import LinkedLayer
    from psd_tools.psd.tagged_blocks import TaggedBlocks
    from services.maker_psd import _downgrade_v8_linked_layers

    entry = LinkedLayer(
        kind=LinkedLayerType.DATA, version=8, uuid="0123456789abcdef0123456789abcdef",
        filename="Logo.png\x00", filetype=b"png ", data=b"fake-embedded-bytes",
        child_id="\x00", mod_time=0.0, lock_state=0,
    )
    psd = PSDImage.new("RGB", (4, 4))
    # a layerless PSD round-trips badly in psd-tools regardless of linked layers
    psd._layers.insert(0, PixelLayer.frompil(PILImage.new("RGB", (4, 4)), psd, name="L", top=0, left=0))
    blocks = TaggedBlocks()
    blocks.set_data(Tag.LINKED_LAYER2, [entry])
    psd._record.layer_and_mask_information.tagged_blocks = blocks

    assert _downgrade_v8_linked_layers(psd) == 1
    assert entry.version == 7

    buf = BytesIO()
    psd.save(buf)
    buf.seek(0)
    reread = PSDImage.open(buf)
    entries = reread._record.layer_and_mask_information.tagged_blocks.get_data(Tag.LINKED_LAYER2)
    assert [e.version for e in entries] == [7]
    assert entries[0].data == b"fake-embedded-bytes"
    assert _downgrade_v8_linked_layers(reread) == 0


@_psd_tools_missing
def test_downgrade_v8_linked_layers_preserves_descriptor_bearing_entries():
    """Version-8 linked-layer entries that carry a contentID descriptor are valid and
    must be preserved (not downgraded); only descriptor-less v8 entries are downgraded.
    Older version-7 entries and their data must pass through untouched."""
    from io import BytesIO
    from PIL import Image as PILImage
    from psd_tools import PSDImage
    from psd_tools.api.layers import PixelLayer
    from psd_tools.constants import LinkedLayerType, Tag
    from psd_tools.psd.descriptor import DescriptorBlock, String
    from psd_tools.psd.linked_layer import LinkedLayer
    from psd_tools.psd.tagged_blocks import TaggedBlocks
    from services.maker_psd import _downgrade_v8_linked_layers

    legacy_entry = LinkedLayer(
        kind=LinkedLayerType.DATA, version=7, uuid="fedcba9876543210fedcba9876543210",
        filename="Legacy.png\x00", filetype=b"png ", data=b"legacy-bytes",
        child_id="\x00", mod_time=0.0, lock_state=0,
    )

    content_id = "content-id-123"
    descriptor = DescriptorBlock()
    descriptor["contentID"] = String(content_id)

    descriptor_entry = LinkedLayer(
        kind=LinkedLayerType.DATA, version=8, uuid="0123456789abcdef0123456789abcdef",
        filename="Logo.png\x00", filetype=b"png ", data=b"fake-embedded-bytes",
        child_id="\x00", mod_time=0.0, lock_state=0,
        content_descriptor=descriptor,
    )

    psd = PSDImage.new("RGB", (4, 4))
    psd._layers.insert(0, PixelLayer.frompil(PILImage.new("RGB", (4, 4)), psd, name="L", top=0, left=0))
    blocks = TaggedBlocks()
    blocks.set_data(Tag.LINKED_LAYER2, [descriptor_entry, legacy_entry])
    psd._record.layer_and_mask_information.tagged_blocks = blocks

    assert _downgrade_v8_linked_layers(psd) == 0
    assert descriptor_entry.version == 8
    assert legacy_entry.version == 7

    buf = BytesIO()
    psd.save(buf)
    buf.seek(0)
    reread = PSDImage.open(buf)
    entries = reread._record.layer_and_mask_information.tagged_blocks.get_data(Tag.LINKED_LAYER2)
    assert [e.version for e in entries] == [8, 7]
    assert entries[0].data == b"fake-embedded-bytes"
    assert entries[1].data == b"legacy-bytes"
    assert entries[0].content_descriptor is not None
    assert entries[0].content_descriptor["contentID"].value == content_id
    assert _downgrade_v8_linked_layers(reread) == 0

    # Stable repeated round-trip.
    first_save = buf.getvalue()
    buf2 = BytesIO()
    reread.save(buf2)
    second_save = buf2.getvalue()
    assert first_save == second_save
    buf2.seek(0)
    reread2 = PSDImage.open(buf2)
    entries2 = reread2._record.layer_and_mask_information.tagged_blocks.get_data(Tag.LINKED_LAYER2)
    assert [e.version for e in entries2] == [8, 7]
    assert entries2[0].content_descriptor["contentID"].value == content_id


# ---------------------------------------------------------------------------
# Shared placement formula: compute_logo_geometry / compute_poster_fit_geometry /
# _measure_logo_density. These back both the PSD export and the plugin's
# Place Logo / Fit Poster buttons, so the values are pinned as a regression guard.
# ---------------------------------------------------------------------------

# At the 1000×1500 reference, the logo bottom edge sits at round(1352.13) = 1352px.
_LOGO_BOTTOM = 1352


@pytest.mark.parametrize(
    "src_w,src_h,density,expected",
    [
        (1000, 1000, 1.0, (101, 101, 449, 1251)),   # square + dense → tight height cap
        (1600, 400, 0.5, (610, 152, 195, 1200)),    # wide banner, normal density
        (788, 131, 0.2, (763, 127, 118, 1225)),     # small sparse banner → sparse boost
    ],
)
def test_compute_logo_geometry_known_values(src_w, src_h, density, expected):
    assert compute_logo_geometry(src_w, src_h, 1000, 1500, density) == expected


def test_compute_logo_geometry_is_centered_and_bottom_anchored():
    for src_w, src_h, density in [(1000, 1000, 1.0), (1600, 400, 0.5), (788, 131, 0.2)]:
        w, h, left, top = compute_logo_geometry(src_w, src_h, 1000, 1500, density)
        assert left == (1000 - w) // 2          # centered horizontally
        assert top + h == _LOGO_BOTTOM          # bottom-anchored
        assert w <= 800                          # never exceeds the hard width cap


def test_compute_logo_geometry_scales_with_canvas():
    # Doubling the canvas doubles the size/anchor (formula scales off the 1000×1500 reference);
    # left stays centered (may differ by 1px from exact doubling due to integer centering).
    sw, sh, sl, st = compute_logo_geometry(1000, 1000, 1000, 1500, 1.0)
    lw, lh, ll, lt = compute_logo_geometry(1000, 1000, 2000, 3000, 1.0)
    assert (lw, lh, lt) == (sw * 2, sh * 2, st * 2)
    assert ll == (2000 - lw) // 2


def test_compute_poster_fit_geometry_cover_fits_to_bottom_bound():
    # 2:3 sources are width-driven — identical to the historical bordered-width fit.
    assert compute_poster_fit_geometry(1000, 1500, 1000, 1375) == (950, 1425, 25, 25)
    assert compute_poster_fit_geometry(800, 1200, 1000, 1375) == (950, 1425, 25, 25)
    # A squarer source is height-driven: it scales up to REACH the bottom bound and overhangs
    # the side borders (centered, left can go negative) instead of leaving a gap above the fade.
    w, h, left, top = compute_poster_fit_geometry(1000, 1200, 1000, 1375)
    assert h == 1350 and top == 25
    assert w == 1125 and left == (1000 - 1125) // 2
    assert top + h == 1375   # bottom lands exactly on the guide


def test_place_poster_default_fills_canvas_without_cropping():
    from PIL import Image
    # 2:3 art fills the canvas edge to edge, as it always has.
    img, left, top = _place_poster(Image.new("RGB", (200, 300)), 1000, 1500, False)
    assert (img.size, left, top) == ((1000, 1500), 0, 0)
    # Tall art (Apple's phone hero) keeps its full height: top-aligned, overhanging the bottom.
    img, left, top = _place_poster(Image.new("RGB", (1680, 3636)), 1000, 1500, False)
    assert (img.size, left, top) == ((1000, 2164), 0, 0)
    # Wide art keeps its full width, centered (left goes negative) — never cut.
    img, left, top = _place_poster(Image.new("RGB", (1600, 900)), 1000, 1500, False)
    assert img.size == (2667, 1500) and left == (1000 - 2667) // 2 and top == 0


def test_find_bottom_guide_y_reads_bundled_templates():
    """Pinned against the real templates: the lowest horizontal guide marks the bottom fade."""
    from pathlib import Path
    from psd_tools import PSDImage
    import services.maker_psd as _mt

    assets = Path(_mt.__file__).parent.parent / "assets"
    assert find_bottom_guide_y(PSDImage.open(assets / "default_template.psd")) == 1375.0
    assert find_bottom_guide_y(PSDImage.open(assets / "default_template_mm2k.psd")) == 1415.65625
    assert find_bottom_guide_y(PSDImage.new("RGB", (100, 100))) is None


def test_measure_logo_density_opaque_vs_transparent():
    assert _measure_logo_density(Image.new("RGBA", (40, 10), (255, 255, 255, 200))) == 1.0
    assert _measure_logo_density(Image.new("RGBA", (10, 10), (0, 0, 0, 0))) == 0.0


# ---------------------------------------------------------------------------
# Where a built PSD's layers go, and the rest of the placement
# ---------------------------------------------------------------------------


def test_build_psd_puts_each_image_in_its_group_under_its_name():
    from pathlib import Path
    from psd_tools import PSDImage
    import services.maker_psd as _mt

    template = Path(_mt.__file__).parent.parent / "assets" / "default_template.psd"
    posters = [_png_bytes((200, 0, 0), (200, 300)), _png_bytes((0, 200, 0), (250, 500))]
    logos = [_png_bytes((10, 20, 30, 255), (400, 100), mode="RGBA"), _png_bytes((90, 0, 0, 255), (300, 300), mode="RGBA")]

    built = PSDImage.open(BytesIO(build_psd(posters, logos, backdrop_bytes_list=[_png_bytes((0, 0, 200), (1920, 1080))],
                                            template_path=template, title="Test Show", year="2026", fit_within_border=True)))

    def held(group: str) -> dict:
        return {layer.name: (layer.size, layer.left, layer.top) for layer in built.find(group)}

    # posters are numbered as picked and fitted down to the template's guide at 1375; the backdrop fits the height
    assert held("POSTER") == {
        "Test Show (2026) 1": ((950, 1425), 25, 25),
        "Test Show (2026) 2": ((950, 1900), 25, 25),
        "Test Show (2026) - Backdrop": ((2667, 1500), -834, 0),
    }
    assert held("LOGO") == {"Test Show (2026) - Logo 1": ((404, 101), 298, 1251), "Test Show (2026) - Logo 2": ((101, 101), 449, 1251)}
    # nothing lands outside the two groups
    assert [layer.name for layer in built] == [layer.name for layer in PSDImage.open(template)]

    one = PSDImage.open(BytesIO(build_psd(posters[:1], logos[:1], template_path=template, title="Test Show", year="2026")))
    assert [layer.name for layer in one.find("POSTER")] == ["Test Show (2026)"]
    assert [layer.name for layer in one.find("LOGO")] == ["Test Show (2026) - Logo"]


@pytest.mark.parametrize("template_name", ["default_template.psd", "default_template_mm2k.psd"])
def test_build_psd_stacks_the_last_picked_poster_on_top_and_backdrops_above_the_posters(template_name):
    from pathlib import Path
    from psd_tools import PSDImage
    import services.maker_psd as _mt

    built = PSDImage.open(BytesIO(build_psd(
        [_png_bytes((200, 0, 0), (200, 300)), _png_bytes((0, 200, 0), (250, 500))], [],
        backdrop_bytes_list=[_png_bytes((0, 0, 200), (1920, 1080)), _png_bytes((0, 0, 90), (1000, 750))],
        template_path=Path(_mt.__file__).parent.parent / "assets" / template_name, title="Test Show", year="2026")))

    # a group is listed from the bottom of the stack up
    assert [(layer.name, layer.size) for layer in built.find("POSTER")] == [
        ("Test Show (2026) 1", (1000, 1500)),
        ("Test Show (2026) 2", (1000, 2000)),
        ("Test Show (2026) - Backdrop 2", (2000, 1500)),
        ("Test Show (2026) - Backdrop 1", (2667, 1500)),
    ]


def test_build_psd_stacks_the_last_picked_logo_on_top():
    from pathlib import Path
    from psd_tools import PSDImage
    import services.maker_psd as _mt

    built = PSDImage.open(BytesIO(build_psd(
        [], [_png_bytes((10, 20, 30, 255), (400, 100), mode="RGBA"), _png_bytes((90, 0, 0, 255), (300, 300), mode="RGBA")],
        template_path=Path(_mt.__file__).parent.parent / "assets" / "default_template.psd", title="Test Show", year="2026")))

    # a group is listed from the bottom of the stack up
    assert [(layer.name, layer.size) for layer in built.find("LOGO")] == [
        ("Test Show (2026) - Logo 1", (404, 101)),
        ("Test Show (2026) - Logo 2", (101, 101)),
    ]


def test_build_psd_on_a_blank_canvas_makes_one_layer_of_each_image():
    from psd_tools import PSDImage

    built = PSDImage.open(BytesIO(build_psd(
        [_png_bytes((200, 0, 0), (200, 300)), _png_bytes((0, 200, 0), (250, 500))],
        [_png_bytes((10, 20, 30, 255), (400, 100), mode="RGBA"), _png_bytes((90, 0, 0, 255), (300, 300), mode="RGBA")],
        backdrop_bytes_list=[_png_bytes((0, 0, 200), (1920, 1080)), _png_bytes((0, 0, 90), (1000, 750))],
        title="Test Show", year="2026")))

    # from the bottom of the stack up, in the order a template build stacks them
    assert [(layer.name, layer.size) for layer in built] == [
        ("Test Show (2026) 1", (1000, 1500)),
        ("Test Show (2026) 2", (1000, 2000)),
        ("Test Show (2026) - Backdrop 2", (2000, 1500)),
        ("Test Show (2026) - Backdrop 1", (2667, 1500)),
        ("Test Show (2026) - Logo 2", (101, 101)),
        ("Test Show (2026) - Logo 1", (404, 101)),
    ]


@pytest.mark.parametrize("posters,logos,backdrops", [(1, 1, 0), (2, 0, 0), (1, 0, 1), (0, 1, 2)])
def test_build_psd_on_a_blank_canvas_never_writes_a_layer_twice(posters, logos, backdrops):
    from psd_tools import PSDImage

    built = PSDImage.open(BytesIO(build_psd(
        [_png_bytes((200, 0, 0), (200, 300))] * posters, [_png_bytes((10, 20, 30, 255), (400, 100), mode="RGBA")] * logos,
        backdrop_bytes_list=[_png_bytes((0, 0, 200), (1920, 1080))] * backdrops, title="Test Show", year="2026")))

    assert len(list(built)) == posters + logos + backdrops


def test_build_psd_repairs_a_templates_smart_objects_and_leaves_a_blank_canvas_alone():
    from pathlib import Path
    from unittest.mock import patch
    import services.maker_psd as _mt

    template = Path(_mt.__file__).parent.parent / "assets" / "default_template.psd"
    with patch.object(_mt, "_downgrade_v8_linked_layers", return_value=0) as downgrade:
        build_psd([_png_bytes((200, 0, 0), (200, 300))], [], template_path=template)
        assert downgrade.call_count == 1
        build_psd([_png_bytes((200, 0, 0), (200, 300))], [])
        assert downgrade.call_count == 1


@pytest.mark.parametrize(
    "src_w,src_h,density,expected",
    [
        (4080, 921, 0.45, (704, 159, 148, 1193)),   # large source → the higher width ceiling
        (900, 300, 0.45, (595, 198, 202, 1154)),    # tall for its width → held at the width floor
        (1200, 200, 0.8, (682, 114, 159, 1238)),    # dense banner → narrowed
    ],
)
def test_compute_logo_geometry_ceiling_floor_and_dense_narrowing(src_w, src_h, density, expected):
    assert compute_logo_geometry(src_w, src_h, 1000, 1500, density) == expected


def test_measure_logo_density_leaves_out_faint_pixels():
    logo = Image.new("RGBA", (10, 10), (255, 255, 255, 10))
    logo.paste((255, 255, 255, 11), (0, 0, 5, 10))
    assert _measure_logo_density(logo) == 0.5


def test_place_poster_fit_reaches_the_guide_or_the_bottom_border():
    img, left, top = _place_poster(Image.new("RGB", (200, 300)), 1000, 1500, True, 1375.0)
    assert (img.size, left, top) == ((950, 1425), 25, 25)
    # no guide: down to 25px above the canvas bottom
    img, left, top = _place_poster(Image.new("RGB", (200, 300)), 1000, 1500, True)
    assert (img.size, left, top) == ((967, 1450), 16, 25)


def test_place_backdrop_fits_the_height_and_centers():
    img, left = _place_backdrop(Image.new("RGB", (1920, 1080)), 1000, 1500)
    assert (img.size, left) == ((2667, 1500), (1000 - 2667) // 2)


def test_place_logo_turns_the_logo_white_and_keeps_its_transparency():
    logo = Image.new("RGBA", (400, 100), (10, 20, 30, 0))
    logo.paste((10, 20, 30, 255), (0, 0, 200, 100))
    img, left, top, density = _place_logo(logo, 1000, 1500)
    assert (img.size, left, top, density) == ((618, 154), 191, 1198, 0.5)
    assert img.convert("RGB").getextrema() == ((255, 255),) * 3
    assert (img.getpixel((0, 0))[3], img.getpixel((img.width - 1, 0))[3]) == (255, 0)


def test_place_logo_as_is_keeps_the_logo_colors_at_the_same_size_and_place():
    logo = Image.new("RGBA", (400, 100), (10, 20, 30, 0))
    logo.paste((10, 20, 30, 255), (0, 0, 200, 100))
    img, left, top, density = _place_logo(logo, 1000, 1500, as_is=True)
    assert (img.size, left, top, density) == ((618, 154), 191, 1198, 0.5)
    assert img.getpixel((0, 0)) == (10, 20, 30, 255)
    assert img.getpixel((img.width - 1, 0))[3] == 0


def test_build_psd_turns_white_only_the_logos_not_marked_as_is():
    from psd_tools import PSDImage

    red = _png_bytes((200, 0, 0, 255), (200, 80), mode="RGBA")
    data = build_psd([], [red, red], title="Dune", year="2021", logo_as_is=[True, False])

    colors = {layer.name: layer.topil().convert("RGB").getpixel((5, 5)) for layer in PSDImage.open(BytesIO(data)).descendants()}
    assert colors == {"Dune (2021) - Logo 1": (200, 0, 0), "Dune (2021) - Logo 2": (255, 255, 255)}


# ---------------------------------------------------------------------------
# The stored preview: redrawn where psd-tools can draw the document, never started where it cannot
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("template_name", ["default_template.psd", "default_template_mm2k.psd"])
def test_build_psd_writes_the_file_a_plain_save_writes(template_name, monkeypatch):
    from pathlib import Path
    import services.maker_psd as _mt

    def build() -> bytes:
        return build_psd([_png_bytes((200, 0, 0), (200, 300))], [_png_bytes((10, 20, 30, 255), (400, 100), mode="RGBA")],
                         template_path=Path(_mt.__file__).parent.parent / "assets" / template_name, title="Test Show", year="2026")

    built = build()
    monkeypatch.setattr(_mt, "_can_draw", lambda psd: True)  # always through psd.save()
    assert built == build()


def test_build_psd_never_renders_the_whole_of_a_document_it_cannot_draw(monkeypatch):
    from pathlib import Path
    from psd_tools import PSDImage
    import services.maker_psd as _mt

    asked = []

    def cannot(group, *args, viewport=None, **kwargs):
        asked.append(viewport)
        raise ImportError("Gradient fills require: scipy")

    monkeypatch.setattr("psd_tools.composite.composite", cannot)
    built = build_psd([_png_bytes((200, 0, 0), (200, 300))], [],
                      template_path=Path(_mt.__file__).parent.parent / "assets" / "default_template.psd", title="Test Show", year="2026")

    assert asked == [(0, 0, 1, 1)]
    assert [layer.name for layer in PSDImage.open(BytesIO(built)).find("POSTER")] == ["Test Show (2026)"]


def test_build_psd_redraws_the_preview_of_a_document_it_can_draw():
    from psd_tools import PSDImage

    built = PSDImage.open(BytesIO(build_psd([_png_bytes((200, 0, 0), (200, 300))], [], title="Test Show", year="2026")))

    # the stored preview, not a render of the layers
    assert built.topil().convert("RGB").getpixel((500, 750)) == (200, 0, 0)
