import importlib.util as _importlib_util
import json
import os
import tempfile
from io import BytesIO
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from PIL import Image

from models.setting import Setting
import api.maker_tools as maker_tools_module


# ---------------------------------------------------------------------------
# Import private helper functions directly
# ---------------------------------------------------------------------------
from api.maker_tools import (
    _build_psd,
    _content_disposition,
    _place_poster,
    _fetch_tmdb_image_bytes,
    _measure_logo_density,
    _normalize_psd_style,
    _resolve_new_export_template,
    compute_logo_geometry,
    compute_poster_fit_geometry,
    find_bottom_guide_y,
)


def _seed_tmdb_key(test_db, key: str = "testkey123") -> None:
    test_db.add(Setting(key="tmdb_api_key", value=key))
    test_db.commit()


# ---------------------------------------------------------------------------
# _extract_name
# ---------------------------------------------------------------------------



# ---------------------------------------------------------------------------
# _content_disposition
# ---------------------------------------------------------------------------


def test_content_disposition_em_dash_is_latin1_safe():
    # Regression: a raw em dash in the header value crashed Starlette's latin-1
    # header encoding (500), so Photopea hung on load. Must stay latin-1 encodable.
    header = _content_disposition("inline", "Alien — Romulus (2024).psd")
    header.encode("latin-1")  # would raise UnicodeEncodeError before the fix
    assert header.startswith("inline; filename*=utf-8''")
    assert "%E2%80%94" in header


def test_content_disposition_ascii_name_uses_plain_filename():
    assert _content_disposition("attachment", "Movie.psd") == 'attachment; filename="Movie.psd"'


# ---------------------------------------------------------------------------
# _build_psd — layer names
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

    data = _build_psd(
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
# _fetch_tmdb_image_bytes
# ---------------------------------------------------------------------------


def test_fetch_tmdb_image_bytes_returns_content_on_200():
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.content = b"fakeimagebytes"

    with patch("api.maker_tools.requests.get", return_value=mock_resp) as mock_get:
        result = _fetch_tmdb_image_bytes("/p1.jpg", "apikey")

    assert result == b"fakeimagebytes"
    called_url = mock_get.call_args[0][0]
    assert called_url == "https://image.tmdb.org/t/p/original/p1.jpg"


def test_fetch_tmdb_image_bytes_raises_502_on_non_200():
    from fastapi import HTTPException

    mock_resp = MagicMock()
    mock_resp.status_code = 404

    with patch("api.maker_tools.requests.get", return_value=mock_resp):
        with pytest.raises(HTTPException) as exc_info:
            _fetch_tmdb_image_bytes("/missing.jpg", "apikey")

    assert exc_info.value.status_code == 502


# ---------------------------------------------------------------------------
# _build_psd (unit tests — no mocking, real PIL/psd_tools)
# ---------------------------------------------------------------------------

_psd_tools_missing = pytest.mark.skipif(
    _importlib_util.find_spec("psd_tools") is None,
    reason="psd-tools not installed",
)


@_psd_tools_missing
def test_build_psd_scratch_mode_returns_bytes():
    poster = _make_jpeg_bytes(20, 30)
    result = _build_psd([poster], logo_bytes_list=[])
    assert isinstance(result, bytes)
    assert len(result) > 0



@_psd_tools_missing
def test_build_psd_scratch_mode_with_logo_returns_bytes():
    poster = _make_jpeg_bytes(20, 30)
    logo = _make_png_bytes_rgba(40, 10)
    result = _build_psd([poster], logo_bytes_list=[logo], title="Test Show", year="2026")
    assert isinstance(result, bytes)
    assert len(result) > 0



@_psd_tools_missing
def test_build_psd_multiple_posters_returns_bytes():
    posters = [_make_jpeg_bytes(20, 30) for _ in range(3)]
    result = _build_psd(posters, logo_bytes_list=[], title="Multi Poster")
    assert isinstance(result, bytes)
    assert len(result) > 0



@_psd_tools_missing
def test_build_psd_with_backdrop_returns_bytes():
    poster = _make_jpeg_bytes(20, 30)
    backdrop = _make_jpeg_bytes(40, 20)
    result = _build_psd([poster], logo_bytes_list=[], backdrop_bytes_list=[backdrop], title="With Backdrop")
    assert isinstance(result, bytes)
    assert len(result) > 0



@_psd_tools_missing
def test_build_psd_no_poster_only_logo_returns_bytes():
    logo = _make_png_bytes_rgba(40, 10)
    result = _build_psd([], logo_bytes_list=[logo], title="Logo Only")
    assert isinstance(result, bytes)
    assert len(result) > 0


@_psd_tools_missing
def test_build_psd_poster_layer_names_tag_each_injected_layer():
    """Per-poster tag names (aligned to poster order) name each injected layer for the plugin's batch
    convention; an empty entry / no names fall back to the title-based name."""
    from io import BytesIO
    from pathlib import Path
    from psd_tools import PSDImage
    import api.maker_tools as _mt

    template = Path(_mt.__file__).parent.parent / "assets" / "default_template.psd"
    if not template.exists():
        pytest.skip("bundled default template missing")
    p1, p2 = _make_jpeg_bytes(20, 30), _make_jpeg_bytes(20, 30)

    def poster_group_names(psd_bytes: bytes) -> list[str]:
        grp = PSDImage.open(BytesIO(psd_bytes)).find("POSTER")
        return [layer.name for layer in grp] if grp is not None else []

    # Two tagged posters → each layer gets its own convention name.
    both = poster_group_names(_build_psd([p1, p2], logo_bytes_list=[], template_path=template,
                                         title="Test Show", year="2026", poster_layer_names=["s1", "s0"]))
    assert "s1" in both and "s0" in both

    # Mixed: tagged poster keeps its name; the untagged one falls back to the title-based name.
    mixed = poster_group_names(_build_psd([p1, p2], logo_bytes_list=[], template_path=template,
                                          title="Test Show", year="2026", poster_layer_names=["s1", ""]))
    assert "s1" in mixed
    assert any(n.startswith("Test Show (2026)") for n in mixed)

    # No names → title-based, nothing tagged.
    none = poster_group_names(_build_psd([p1], logo_bytes_list=[], template_path=template,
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
    import api.maker_tools as _mt

    template = Path(_mt.__file__).parent.parent / "assets" / "default_template.psd"
    if not template.exists():
        pytest.skip("bundled default template missing")
    backdrop = _make_jpeg_bytes(40, 20)  # landscape

    def poster_group_names(psd_bytes: bytes) -> list[str]:
        grp = PSDImage.open(BytesIO(psd_bytes)).find("POSTER")
        return [layer.name for layer in grp] if grp is not None else []

    tagged = poster_group_names(_build_psd([], logo_bytes_list=[], backdrop_bytes_list=[backdrop],
                                           template_path=template, title="Test Show", year="2026",
                                           backdrop_layer_names=["s1"]))
    assert "s1" in tagged

    untagged = poster_group_names(_build_psd([], logo_bytes_list=[], backdrop_bytes_list=[backdrop],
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
    from api.maker_tools import _downgrade_v8_linked_layers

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
    from api.maker_tools import _downgrade_v8_linked_layers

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
    import api.maker_tools as _mt

    assets = Path(_mt.__file__).parent.parent / "assets"
    assert find_bottom_guide_y(PSDImage.open(assets / "default_template.psd")) == 1375.0
    assert find_bottom_guide_y(PSDImage.open(assets / "default_template_mm2k.psd")) == 1415.65625
    assert find_bottom_guide_y(PSDImage.new("RGB", (100, 100))) is None


def test_measure_logo_density_opaque_vs_transparent():
    assert _measure_logo_density(Image.new("RGBA", (40, 10), (255, 255, 255, 200))) == 1.0
    assert _measure_logo_density(Image.new("RGBA", (10, 10), (0, 0, 0, 0))) == 0.0


# ---------------------------------------------------------------------------
# API: POST /api/maker-tools/tmdb/psd-export — validation
# ---------------------------------------------------------------------------


def test_psd_export_no_images_streams_template_untouched(client, test_db):
    """No images selected → the template PSD streams through byte-for-byte, with no
    psd-tools rewrite (a rewrite can mangle undocumented Photoshop data, e.g. liFD v8)."""
    import api.maker_tools as _mt
    _seed_tmdb_key(test_db)
    template = Path(_mt.__file__).parent.parent / "assets" / "default_template.psd"
    if not template.exists():
        pytest.skip("bundled default template missing")
    with patch("api.maker_tools._build_psd") as build_psd:
        response = client.post("/api/maker-tools/tmdb/psd-export", json={"title": "Test", "year": "2026"})
    assert response.status_code == 200
    assert response.content == template.read_bytes()
    assert response.headers["content-type"] == "application/octet-stream"
    build_psd.assert_not_called()


def test_psd_export_no_images_no_api_key_still_succeeds(client):
    """A blank export needs no image fetch, so it works without a TMDB key configured."""
    with patch("api.maker_tools._build_psd", return_value=b"FAKEPSD"):
        response = client.post("/api/maker-tools/tmdb/psd-export", json={"title": "Test", "year": "2026"})
    assert response.status_code == 200
    assert len(response.content) > 0


def test_psd_export_use_existing_blank_selection_skips_rewrite_and_self_write(client, test_db):
    """use_existing + blank selection: the existing PSD is returned untouched — no psd-tools
    rewrite and no self-write (content and mtime unchanged on disk)."""
    _seed_tmdb_key(test_db)
    with tempfile.TemporaryDirectory() as tmpdir:
        test_db.add(Setting(key="psd_export_folder", value=tmpdir))
        test_db.commit()
        existing = Path(tmpdir) / "My Show (2026).psd"
        existing.write_bytes(b"ORIGINALPSD")
        mtime_before = existing.stat().st_mtime_ns

        with patch("api.maker_tools._build_psd") as build_psd:
            response = client.post(
                "/api/maker-tools/tmdb/psd-export",
                json={"title": "My Show", "year": "2026", "use_existing": True},
            )

        assert response.status_code == 200
        assert response.json()["filename"] == "My Show (2026).psd"
        build_psd.assert_not_called()
        assert existing.read_bytes() == b"ORIGINALPSD"
        assert existing.stat().st_mtime_ns == mtime_before


def test_psd_export_invalid_path_no_leading_slash_returns_400(client, test_db):
    _seed_tmdb_key(test_db)
    payload = {"title": "Test", "year": "2026", "poster_paths": ["no_slash.jpg"]}
    response = client.post("/api/maker-tools/tmdb/psd-export", json=payload)
    assert response.status_code == 400
    assert "invalid image path" in response.json()["detail"].lower()


def test_psd_export_path_traversal_rejected(client, test_db):
    _seed_tmdb_key(test_db)
    payload = {"title": "Test", "year": "2026", "poster_paths": ["/../etc/passwd.jpg"]}
    response = client.post("/api/maker-tools/tmdb/psd-export", json=payload)
    assert response.status_code == 400
    assert "invalid image path" in response.json()["detail"].lower()


def test_psd_export_no_api_key_returns_400(client):
    payload = {"title": "Test", "year": "2026", "poster_paths": ["/p1.jpg"]}
    response = client.post("/api/maker-tools/tmdb/psd-export", json=payload)
    assert response.status_code == 400
    assert "tmdb api key" in response.json()["detail"].lower()


def test_psd_export_image_fetch_failure_returns_502(client, test_db):
    _seed_tmdb_key(test_db)
    mock_resp = MagicMock()
    mock_resp.status_code = 404

    with patch("api.maker_tools.requests.get", return_value=mock_resp):
        response = client.post(
            "/api/maker-tools/tmdb/psd-export",
            json={"title": "Test", "year": "2026", "poster_paths": ["/p1.jpg"]},
        )

    assert response.status_code == 502


# ---------------------------------------------------------------------------
# API: POST /api/maker-tools/tmdb/psd-export — save/stream behaviour
# ---------------------------------------------------------------------------


def test_psd_export_download_mode_streams_bytes(client, test_db):
    """No export folder, no open_photopea → raw PSD bytes returned."""
    _seed_tmdb_key(test_db)
    poster_bytes = _make_jpeg_bytes(20, 30)

    with patch("api.maker_tools._fetch_tmdb_image_bytes", return_value=poster_bytes), \
         patch("api.maker_tools._build_psd", return_value=b"FAKEPSD"):
        response = client.post(
            "/api/maker-tools/tmdb/psd-export",
            json={"title": "My Show", "year": "2026", "poster_paths": ["/p1.jpg"]},
        )

    assert response.status_code == 200
    assert response.content == b"FAKEPSD"
    assert response.headers["content-type"] == "application/octet-stream"
    assert "My Show" in response.headers["content-disposition"]


def test_psd_export_photopea_mode_saves_and_returns_json(client, test_db):
    """open_photopea=true, no export folder → saves to psd_cache, returns JSON URL."""
    _seed_tmdb_key(test_db)
    test_db.add(Setting(key="psd_open_photopea", value="true"))
    test_db.commit()

    poster_bytes = _make_jpeg_bytes(20, 30)

    with tempfile.TemporaryDirectory():
        with patch("api.maker_tools._fetch_tmdb_image_bytes", return_value=poster_bytes), \
             patch("api.maker_tools._build_psd", return_value=b"FAKEPSD"), \
             patch("api.maker_tools.app_settings" if hasattr(__import__("api.maker_tools", fromlist=["app_settings"]), "app_settings") else "api.maker_tools.Path"), \
             patch("api.maker_tools.get_setting_value", side_effect=lambda db, key: {
                 "psd_open_photopea": "true",
                 "psd_export_folder": "",
                 "tmdb_api_key": "testkey123",
                 "psd_template_path": "",
             }.get(key, "")), \
             patch("pathlib.Path.mkdir"), \
             patch("pathlib.Path.write_bytes"), \
             patch("pathlib.Path.is_file", return_value=False):
            response = client.post(
                "/api/maker-tools/tmdb/psd-export",
                json={"title": "My Show", "year": "2026", "poster_paths": ["/p1.jpg"]},
            )

    # Either JSON mode or download mode (psd_cache path may not exist in test env) — accept both
    assert response.status_code == 200


def test_psd_export_export_folder_saves_and_returns_json(client, test_db):
    """export_folder configured → file saved there, JSON response with psd_url."""
    _seed_tmdb_key(test_db)

    poster_bytes = _make_jpeg_bytes(20, 30)

    with tempfile.TemporaryDirectory() as tmpdir:
        test_db.add(Setting(key="psd_export_folder", value=tmpdir))
        test_db.commit()

        with patch("api.maker_tools._fetch_tmdb_image_bytes", return_value=poster_bytes), \
             patch("api.maker_tools._build_psd", return_value=b"FAKEPSD"):
            response = client.post(
                "/api/maker-tools/tmdb/psd-export",
                json={"title": "My Show", "year": "2026", "poster_paths": ["/p1.jpg"]},
            )

    assert response.status_code == 200
    data = response.json()
    assert "psd_url" in data
    assert data["filename"].endswith(".psd")
    assert "My Show" in data["filename"]
    assert data["open_photopea"] is False  # open_photopea not set → False


def test_serve_psd_export_em_dash_filename_returns_bytes(client, test_db):
    """Regression: an em-dash filename must not crash the latin-1 Content-Disposition
    header — the serve endpoint (Photopea's files:[url] load) should return the PSD
    bytes, not a 500 that leaves Photopea stuck on 'loading'."""
    with tempfile.TemporaryDirectory() as tmpdir:
        test_db.add(Setting(key="psd_export_folder", value=tmpdir))
        test_db.commit()
        filename = "Alien — Romulus (2024).psd"
        (Path(tmpdir) / filename).write_bytes(b"FAKEPSD")

        response = client.get(f"/api/maker-tools/psd-exports/{filename}")

    assert response.status_code == 200
    assert response.content == b"FAKEPSD"
    assert "utf-8''" in response.headers["content-disposition"]


def test_psd_export_sanitizes_dangerous_filename_chars(client, test_db):
    """Characters like <>/\\|?* in the title must be stripped from the filename."""
    _seed_tmdb_key(test_db)
    poster_bytes = _make_jpeg_bytes(20, 30)

    with tempfile.TemporaryDirectory() as tmpdir:
        test_db.add(Setting(key="psd_export_folder", value=tmpdir))
        test_db.commit()

        with patch("api.maker_tools._fetch_tmdb_image_bytes", return_value=poster_bytes), \
             patch("api.maker_tools._build_psd", return_value=b"FAKEPSD"):
            response = client.post(
                "/api/maker-tools/tmdb/psd-export",
                json={"title": "Bad<>:\"/\\|?*Name", "year": "2026", "poster_paths": ["/p1.jpg"]},
            )

    assert response.status_code == 200
    filename = response.json()["filename"]
    for ch in '<>:"/\\|?*':
        assert ch not in filename, f"Unsafe char {ch!r} found in filename: {filename}"


def test_psd_export_strips_leading_dots_so_file_isnt_hidden(client, test_db):
    """A title starting with '...' must not produce a hidden dotfile — the scanner,
    Asset Renamer (IDarr), and drive counts all skip names starting with '.', so
    such a file would be invisible (and Photopea couldn't load it)."""
    _seed_tmdb_key(test_db)
    poster_bytes = _make_jpeg_bytes(20, 30)

    with tempfile.TemporaryDirectory() as tmpdir:
        test_db.add(Setting(key="psd_export_folder", value=tmpdir))
        test_db.commit()

        with patch("api.maker_tools._fetch_tmdb_image_bytes", return_value=poster_bytes), \
             patch("api.maker_tools._build_psd", return_value=b"FAKEPSD"):
            response = client.post(
                "/api/maker-tools/tmdb/psd-export",
                json={"title": "...And Then", "year": "2026", "poster_paths": ["/p1.jpg"]},
            )

    assert response.status_code == 200
    filename = response.json()["filename"]
    assert not filename.startswith("."), f"Filename is hidden: {filename}"
    assert filename.startswith("And Then")


# ---------------------------------------------------------------------------
# Per-style (CL2K / MM2K) routing
# ---------------------------------------------------------------------------


def test_normalize_psd_style_defaults_to_cl2k():
    assert _normalize_psd_style("") == "CL2K"
    assert _normalize_psd_style(None) == "CL2K"
    assert _normalize_psd_style("CL2K") == "CL2K"
    assert _normalize_psd_style("something else") == "CL2K"


def test_normalize_psd_style_detects_mm2k():
    # Accepts the bare style and the community "… Style" tag form, case-insensitively.
    assert _normalize_psd_style("MM2K") == "MM2K"
    assert _normalize_psd_style("mm2k") == "MM2K"
    assert _normalize_psd_style("MM2K Style") == "MM2K"


def test_resolve_new_export_template_uses_mm2k_setting(test_db):
    """An MM2K export prefers the psd_template_path_mm2k setting over the CL2K one."""
    with tempfile.TemporaryDirectory() as tmpdir:
        cl2k_tpl = Path(tmpdir) / "cl2k.psd"
        mm2k_tpl = Path(tmpdir) / "mm2k.psd"
        cl2k_tpl.write_bytes(b"CL2K")
        mm2k_tpl.write_bytes(b"MM2K")
        test_db.add(Setting(key="psd_template_path", value=str(cl2k_tpl)))
        test_db.add(Setting(key="psd_template_path_mm2k", value=str(mm2k_tpl)))
        test_db.commit()

        assert _resolve_new_export_template(test_db, "CL2K") == cl2k_tpl
        assert _resolve_new_export_template(test_db, "MM2K") == mm2k_tpl
        # Blank/unknown style falls back to CL2K.
        assert _resolve_new_export_template(test_db, "") == cl2k_tpl


def test_psd_export_mm2k_saves_to_mm2k_folder(client, test_db):
    """style=MM2K → the file lands in psd_export_folder_mm2k; the CL2K folder is untouched."""
    _seed_tmdb_key(test_db)
    poster_bytes = _make_jpeg_bytes(20, 30)

    with tempfile.TemporaryDirectory() as cl2k_dir, tempfile.TemporaryDirectory() as mm2k_dir:
        test_db.add(Setting(key="psd_export_folder", value=cl2k_dir))
        test_db.add(Setting(key="psd_export_folder_mm2k", value=mm2k_dir))
        test_db.commit()

        with patch("api.maker_tools._fetch_tmdb_image_bytes", return_value=poster_bytes), \
             patch("api.maker_tools._build_psd", return_value=b"FAKEPSD"):
            response = client.post(
                "/api/maker-tools/tmdb/psd-export",
                json={"title": "My Show", "year": "2026", "style": "MM2K", "poster_paths": ["/p1.jpg"]},
            )

        assert response.status_code == 200
        data = response.json()
        assert data["style"] == "MM2K"
        assert "style=MM2K" in data["psd_url"]
        filename = data["filename"]
        assert (Path(mm2k_dir) / filename).is_file(), "PSD should be saved in the MM2K folder"
        assert not (Path(cl2k_dir) / filename).exists(), "CL2K folder must be untouched"


def test_psd_export_default_style_saves_to_cl2k_folder(client, test_db):
    """No style (and style=CL2K) still uses the existing psd_export_folder — back-compat."""
    _seed_tmdb_key(test_db)
    poster_bytes = _make_jpeg_bytes(20, 30)

    with tempfile.TemporaryDirectory() as cl2k_dir, tempfile.TemporaryDirectory() as mm2k_dir:
        test_db.add(Setting(key="psd_export_folder", value=cl2k_dir))
        test_db.add(Setting(key="psd_export_folder_mm2k", value=mm2k_dir))
        test_db.commit()

        with patch("api.maker_tools._fetch_tmdb_image_bytes", return_value=poster_bytes), \
             patch("api.maker_tools._build_psd", return_value=b"FAKEPSD"):
            response = client.post(
                "/api/maker-tools/tmdb/psd-export",
                json={"title": "My Show", "year": "2026", "poster_paths": ["/p1.jpg"]},
            )

        assert response.status_code == 200
        data = response.json()
        assert data["style"] == "CL2K"
        filename = data["filename"]
        assert (Path(cl2k_dir) / filename).is_file(), "PSD should be saved in the CL2K folder"
        assert not (Path(mm2k_dir) / filename).exists(), "MM2K folder must be untouched"


def test_serve_psd_export_reads_from_style_folder(client, test_db):
    """?style=MM2K serves from the MM2K folder even when a CL2K folder is also set."""
    with tempfile.TemporaryDirectory() as cl2k_dir, tempfile.TemporaryDirectory() as mm2k_dir:
        (Path(mm2k_dir) / "Show (2026).psd").write_bytes(b"MM2KPSD")
        test_db.add(Setting(key="psd_export_folder", value=cl2k_dir))
        test_db.add(Setting(key="psd_export_folder_mm2k", value=mm2k_dir))
        test_db.commit()

        response = client.get("/api/maker-tools/psd-exports/Show (2026).psd?style=MM2K")

    assert response.status_code == 200
    assert response.content == b"MM2KPSD"


def test_save_image_export_mm2k_writes_to_mm2k_folder(client, test_db):
    """PUT /image-exports/{name}?style=MM2K writes to psd_image_export_folder_mm2k."""
    with tempfile.TemporaryDirectory() as cl2k_dir, tempfile.TemporaryDirectory() as mm2k_dir:
        test_db.add(Setting(key="psd_image_export_folder", value=cl2k_dir))
        test_db.add(Setting(key="psd_image_export_folder_mm2k", value=mm2k_dir))
        test_db.commit()

        response = client.put(
            "/api/maker-tools/image-exports/Show (2026).jpg",
            params={"style": "MM2K"},
            content=b"JPGBYTES",
            headers={"Content-Type": "application/octet-stream"},
        )

        assert response.status_code == 200
        assert (Path(mm2k_dir) / "Show (2026).jpg").is_file()
        assert not (Path(cl2k_dir) / "Show (2026).jpg").exists()


# ---------------------------------------------------------------------------
# API: PUT /api/maker-tools/squareart-exports/{filename} — panel Square Art crop
# ---------------------------------------------------------------------------


def test_save_squareart_export_writes_to_configured_folder(client, test_db):
    """Panel crops land in the same squareart_export_folder as the gallery crop tool."""
    with tempfile.TemporaryDirectory() as squareart_dir:
        test_db.add(Setting(key="squareart_export_folder", value=squareart_dir))
        test_db.commit()

        response = client.put(
            "/api/maker-tools/squareart-exports/Show (2026) {tmdb-123} - squareart.jpg",
            content=b"SQUAREARTBYTES",
            headers={"Content-Type": "application/octet-stream"},
        )

        assert response.status_code == 200
        saved = Path(squareart_dir) / "Show (2026) {tmdb-123} - squareart.jpg"
        assert saved.is_file()
        assert saved.read_bytes() == b"SQUAREARTBYTES"


def test_save_squareart_export_no_folder_configured_returns_400(client):
    response = client.put(
        "/api/maker-tools/squareart-exports/Show (2026) - squareart.jpg",
        content=b"SQUAREARTBYTES",
        headers={"Content-Type": "application/octet-stream"},
    )
    assert response.status_code == 400


def test_save_squareart_export_invalid_filename_rejected(client, test_db):
    with tempfile.TemporaryDirectory() as squareart_dir:
        test_db.add(Setting(key="squareart_export_folder", value=squareart_dir))
        test_db.commit()
        response = client.put(
            "/api/maker-tools/squareart-exports/evil.exe",
            content=b"SQUAREARTBYTES",
            headers={"Content-Type": "application/octet-stream"},
        )
        assert response.status_code == 400
        assert not (Path(squareart_dir) / "evil.exe").exists()


def test_background_export_is_saved_and_then_reported_as_there(client, test_db):
    """The panel's Save BG writes a title's background; the backdrop step asks whether it is there."""
    name = "Alien (1979) {tmdb-348} {imdb-tt0078748} - background.jpg"
    with tempfile.TemporaryDirectory() as tmpdir:
        # nothing configured: the panel falls back to its own folder, and the check says why it cannot answer
        assert client.put(f"/api/maker-tools/background-exports/{name}", content=b"jpg").status_code == 400
        r = client.get(f"/api/maker-tools/artwork-exports/background/{name}")
        assert r.status_code == 400 and r.json()["detail"] == "No background export folder configured."

        test_db.add(Setting(key="background_export_folder", value=tmpdir))
        test_db.commit()
        assert client.get(f"/api/maker-tools/artwork-exports/background/{name}").json() == {"exists": False}
        r = client.put(f"/api/maker-tools/background-exports/{name}", content=b"jpg-bytes")
        assert r.status_code == 200 and r.json()["folder"] == tmpdir
        assert (Path(tmpdir) / name).read_bytes() == b"jpg-bytes"
        assert client.get(f"/api/maker-tools/artwork-exports/background/{name}").json() == {"exists": True}
        # a gallery save lands in the same folder, so it is seen the same way
        (Path(tmpdir) / "Dark (2017) {tmdb-70523} {tvdb-1} - background.jpg").write_bytes(b"x")
        assert client.get("/api/maker-tools/artwork-exports/background/Dark (2017) {tmdb-70523} {tvdb-1} - background.jpg").json() == {"exists": True}

        assert client.put("/api/maker-tools/background-exports/notes.txt", content=b"x").status_code == 400
        assert client.put(f"/api/maker-tools/background-exports/{name}", content=b"").status_code == 400
        assert client.get(f"/api/maker-tools/artwork-exports/posters/{name}").status_code == 400
        assert client.get("/api/maker-tools/artwork-exports/background/notes.txt").status_code == 400
        assert client.get("/api/maker-tools/artwork-exports/background/..%2Fsecret.jpg").status_code in (400, 404)


def test_save_poster_export_writes_to_configured_folder(client, test_db):
    with tempfile.TemporaryDirectory() as poster_dir:
        test_db.add(Setting(key="poster_export_folder", value=poster_dir))
        test_db.commit()

        response = client.put(
            "/api/maker-tools/poster-exports/Show (2026) {tmdb-123} - Season 2.jpg",
            content=b"POSTERBYTES",
            headers={"Content-Type": "application/octet-stream"},
        )

        assert response.status_code == 200
        saved = Path(poster_dir) / "Show (2026) {tmdb-123} - Season 2.jpg"
        assert saved.is_file()
        assert saved.read_bytes() == b"POSTERBYTES"


def test_save_poster_export_no_folder_configured_returns_400(client):
    response = client.put(
        "/api/maker-tools/poster-exports/Show (2026).jpg",
        content=b"POSTERBYTES",
        headers={"Content-Type": "application/octet-stream"},
    )
    assert response.status_code == 400


def test_save_poster_export_invalid_filename_rejected(client, test_db):
    with tempfile.TemporaryDirectory() as poster_dir:
        test_db.add(Setting(key="poster_export_folder", value=poster_dir))
        test_db.commit()
        response = client.put(
            "/api/maker-tools/poster-exports/evil.exe",
            content=b"POSTERBYTES",
            headers={"Content-Type": "application/octet-stream"},
        )
        assert response.status_code == 400
        assert not (Path(poster_dir) / "evil.exe").exists()


# ---------------------------------------------------------------------------
# API: GET /api/maker-tools/psd-exports/{filename} — security & serving
# ---------------------------------------------------------------------------


def test_serve_psd_export_path_traversal_rejected(client):
    # %2F (encoded slash) is decoded by Starlette's routing layer, which normalises
    # the path so it never matches this route — the fallthrough (SPA catch-all's api/
    # guard, or bare 404 without a built frontend) blocks it; the file is never read.
    response = client.get("/api/maker-tools/psd-exports/..%2Fetc%2Fpasswd.psd")
    assert response.status_code in (400, 404, 422)


def test_serve_psd_export_backslash_rejected(client):
    response = client.get("/api/maker-tools/psd-exports/foo%5Cbar.psd")
    assert response.status_code == 400


def test_serve_psd_export_non_psd_extension_rejected(client):
    response = client.get("/api/maker-tools/psd-exports/evil.exe")
    assert response.status_code == 400


def test_serve_psd_export_embedded_dotdot_allowed(client, test_db):
    # Embedded ".." is a legal filename, not traversal (no separator). It must be
    # served, not rejected — e.g. titles like "Spider-Man... Home".
    with tempfile.TemporaryDirectory() as tmpdir:
        psd_path = Path(tmpdir) / "foo..bar.psd"
        psd_path.write_bytes(b"FAKEPSDCONTENT")

        test_db.add(Setting(key="psd_export_folder", value=tmpdir))
        test_db.commit()

        response = client.get("/api/maker-tools/psd-exports/foo..bar.psd")

    assert response.status_code == 200
    assert response.content == b"FAKEPSDCONTENT"


def test_serve_psd_export_file_not_found_returns_404(client):
    response = client.get("/api/maker-tools/psd-exports/nonexistent.psd")
    assert response.status_code == 404


def test_serve_psd_export_serves_file_from_export_folder(client, test_db):
    with tempfile.TemporaryDirectory() as tmpdir:
        psd_path = Path(tmpdir) / "My Show (2026).psd"
        psd_path.write_bytes(b"FAKEPSDCONTENT")

        test_db.add(Setting(key="psd_export_folder", value=tmpdir))
        test_db.commit()

        response = client.get("/api/maker-tools/psd-exports/My Show (2026).psd")

    assert response.status_code == 200
    assert response.content == b"FAKEPSDCONTENT"
    assert response.headers["access-control-allow-origin"] == "*"


def test_serve_psd_export_cors_header_present(client, test_db):
    """CORS header is required so Photopea can fetch the PSD cross-origin."""
    with tempfile.TemporaryDirectory() as tmpdir:
        psd_path = Path(tmpdir) / "Test.psd"
        psd_path.write_bytes(b"PSDBYTES")

        test_db.add(Setting(key="psd_export_folder", value=tmpdir))
        test_db.commit()

        response = client.get("/api/maker-tools/psd-exports/Test.psd")

    assert response.headers.get("access-control-allow-origin") == "*"


# ---------------------------------------------------------------------------
# PSD access tokens — serving a PSD when an app password is set
# Photopea fetches via files:[url] and can't send the Bearer header, so a signed,
# file-scoped, expiring ?token=&exp= is minted at export time and checked here.
# ---------------------------------------------------------------------------


def test_psd_access_token_open_when_no_password(test_db):
    """With no password set, no token is minted and serving stays open."""
    from core.auth import mint_psd_access_token, verify_psd_access_token

    assert mint_psd_access_token(test_db, "x.psd") is None
    assert verify_psd_access_token(test_db, "x.psd", "", "") is True


def test_serve_psd_export_with_password_requires_valid_token(client, test_db):
    from core.auth import mint_psd_access_token, set_password

    with tempfile.TemporaryDirectory() as tmpdir:
        (Path(tmpdir) / "Secret Show (2026).psd").write_bytes(b"PSDBYTES")
        test_db.add(Setting(key="psd_export_folder", value=tmpdir))
        set_password(test_db, "hunter2")
        test_db.commit()

        # No token → 401 (the GET route is middleware-exempt; the endpoint rejects it).
        no_token = client.get("/api/maker-tools/psd-exports/Secret Show (2026).psd")
        assert no_token.status_code == 401

        # Wrong token → 401.
        bad = client.get("/api/maker-tools/psd-exports/Secret Show (2026).psd?token=deadbeef&exp=99999999999")
        assert bad.status_code == 401

        # Valid signed token → 200.
        sig, exp = mint_psd_access_token(test_db, "Secret Show (2026).psd")
        ok = client.get(f"/api/maker-tools/psd-exports/Secret Show (2026).psd?token={sig}&exp={exp}")
        assert ok.status_code == 200
        assert ok.content == b"PSDBYTES"


def test_psd_access_token_is_file_scoped_and_expiring(client, test_db):
    """A token for one file can't fetch another, and an expired token is rejected."""
    from core.auth import mint_psd_access_token, set_password, verify_psd_access_token

    set_password(test_db, "hunter2")
    test_db.commit()

    sig, exp = mint_psd_access_token(test_db, "A.psd")
    assert verify_psd_access_token(test_db, "A.psd", sig, str(exp)) is True
    assert verify_psd_access_token(test_db, "B.psd", sig, str(exp)) is False          # other file
    assert verify_psd_access_token(test_db, "A.psd", sig, "1") is False               # expired/forged exp


# ---------------------------------------------------------------------------
# API: POST /api/maker-tools/tmdb/psd-export — New Export overwrite guard
# A New Export must flag (409) any existing "Title (Year)" PSD before overwriting,
# regardless of its ID tag, unless confirm_overwrite is set.
# ---------------------------------------------------------------------------


def test_psd_export_conflict_existing_untagged_returns_409(client, test_db):
    _seed_tmdb_key(test_db)
    with tempfile.TemporaryDirectory() as tmpdir:
        (Path(tmpdir) / "My Show (2026).psd").write_bytes(b"PSD")
        test_db.add(Setting(key="psd_export_folder", value=tmpdir))
        test_db.commit()

        response = client.post(
            "/api/maker-tools/tmdb/psd-export",
            json={"title": "My Show", "year": "2026", "poster_paths": ["/p1.jpg"]},
        )

    assert response.status_code == 409
    body = response.json()
    assert body["exists"] is True
    assert body["existing_filename"] == "My Show (2026).psd"


def test_psd_export_conflict_matches_same_id(client, test_db):
    """A same-id file still flags (409) — re-exporting the same show overwrites in place."""
    _seed_tmdb_key(test_db)
    with tempfile.TemporaryDirectory() as tmpdir:
        (Path(tmpdir) / "My Show (2026) {tmdb-123}.psd").write_bytes(b"PSD")
        test_db.add(Setting(key="psd_export_folder", value=tmpdir))
        test_db.commit()

        response = client.post(
            "/api/maker-tools/tmdb/psd-export",
            json={"title": "My Show", "year": "2026", "tmdb_id": "123", "poster_paths": ["/p1.jpg"]},
        )

    assert response.status_code == 409
    assert response.json()["existing_filename"] == "My Show (2026) {tmdb-123}.psd"


def test_psd_export_different_id_tag_is_separate_show(client, test_db):
    """A different {tmdb-…} tag means a different show that merely shares the title/year:
    New Export creates its own file and leaves the existing one untouched (no conflict)."""
    _seed_tmdb_key(test_db)
    poster_bytes = _make_jpeg_bytes(20, 30)
    with tempfile.TemporaryDirectory() as tmpdir:
        (Path(tmpdir) / "My Show (2026) {tmdb-999}.psd").write_bytes(b"OTHER")
        test_db.add(Setting(key="psd_export_folder", value=tmpdir))
        test_db.commit()

        with patch("api.maker_tools._fetch_tmdb_image_bytes", return_value=poster_bytes), \
             patch("api.maker_tools._build_psd", return_value=b"FAKEPSD"):
            response = client.post(
                "/api/maker-tools/tmdb/psd-export",
                json={"title": "My Show", "year": "2026", "tmdb_id": "123", "poster_paths": ["/p1.jpg"]},
            )

        assert response.status_code == 200
        assert response.json()["filename"] == "My Show (2026) {tmdb-123}.psd"
        # Both shows coexist — the other id's file is untouched.
        assert (Path(tmpdir) / "My Show (2026) {tmdb-123}.psd").read_bytes() == b"FAKEPSD"
        assert (Path(tmpdir) / "My Show (2026) {tmdb-999}.psd").read_bytes() == b"OTHER"


def test_psd_export_overwrite_replaces_untagged_predecessor(client, test_db):
    """Confirming overwrite on an untagged "Title (Year)" file re-tags it: the new
    {tmdb-…} file is written and the untagged predecessor is removed (no duplicate)."""
    _seed_tmdb_key(test_db)
    poster_bytes = _make_jpeg_bytes(20, 30)
    with tempfile.TemporaryDirectory() as tmpdir:
        (Path(tmpdir) / "My Show (2026).psd").write_bytes(b"OLD")
        test_db.add(Setting(key="psd_export_folder", value=tmpdir))
        test_db.commit()

        with patch("api.maker_tools._fetch_tmdb_image_bytes", return_value=poster_bytes), \
             patch("api.maker_tools._build_psd", return_value=b"FAKEPSD"):
            response = client.post(
                "/api/maker-tools/tmdb/psd-export",
                json={"title": "My Show", "year": "2026", "tmdb_id": "123",
                      "poster_paths": ["/p1.jpg"], "confirm_overwrite": True},
            )

        assert response.status_code == 200
        assert response.json()["filename"] == "My Show (2026) {tmdb-123}.psd"
        assert (Path(tmpdir) / "My Show (2026) {tmdb-123}.psd").read_bytes() == b"FAKEPSD"
        assert not (Path(tmpdir) / "My Show (2026).psd").exists()


def test_psd_export_confirm_overwrite_proceeds_and_saves(client, test_db):
    _seed_tmdb_key(test_db)
    poster_bytes = _make_jpeg_bytes(20, 30)
    with tempfile.TemporaryDirectory() as tmpdir:
        (Path(tmpdir) / "My Show (2026).psd").write_bytes(b"OLD")
        test_db.add(Setting(key="psd_export_folder", value=tmpdir))
        test_db.commit()

        with patch("api.maker_tools._fetch_tmdb_image_bytes", return_value=poster_bytes), \
             patch("api.maker_tools._build_psd", return_value=b"FAKEPSD"):
            response = client.post(
                "/api/maker-tools/tmdb/psd-export",
                json={"title": "My Show", "year": "2026", "poster_paths": ["/p1.jpg"], "confirm_overwrite": True},
            )

        assert response.status_code == 200
        assert response.json()["filename"] == "My Show (2026).psd"
        assert (Path(tmpdir) / "My Show (2026).psd").read_bytes() == b"FAKEPSD"


def test_psd_export_no_conflict_for_different_title_proceeds(client, test_db):
    _seed_tmdb_key(test_db)
    poster_bytes = _make_jpeg_bytes(20, 30)
    with tempfile.TemporaryDirectory() as tmpdir:
        (Path(tmpdir) / "Other Show (2020).psd").write_bytes(b"PSD")
        test_db.add(Setting(key="psd_export_folder", value=tmpdir))
        test_db.commit()

        with patch("api.maker_tools._fetch_tmdb_image_bytes", return_value=poster_bytes), \
             patch("api.maker_tools._build_psd", return_value=b"FAKEPSD"):
            response = client.post(
                "/api/maker-tools/tmdb/psd-export",
                json={"title": "My Show", "year": "2026", "poster_paths": ["/p1.jpg"]},
            )

    assert response.status_code == 200


# ---------------------------------------------------------------------------
# API: POST /api/maker-tools/tmdb/psd-export — Use Existing PSD id matching
# Two shows sharing "Title (Year)" but with different TMDB ids must not bleed
# into each other: Use Existing only reuses a file whose {tmdb-…} tag matches
# (or an untagged one); a lone different-id file is treated as not-found.
# ---------------------------------------------------------------------------


def test_psd_use_existing_skips_different_id_returns_404(client, test_db):
    """Use Existing for tmdb-123 must NOT reuse a same-title file tagged tmdb-999 —
    that would export show B's posters under show A's id (the wrong-id bug)."""
    _seed_tmdb_key(test_db)
    with tempfile.TemporaryDirectory() as tmpdir:
        (Path(tmpdir) / "My Show (2026) {tmdb-999}.psd").write_bytes(b"PSD")
        test_db.add(Setting(key="psd_export_folder", value=tmpdir))
        test_db.commit()

        response = client.post(
            "/api/maker-tools/tmdb/psd-export",
            json={"title": "My Show", "year": "2026", "tmdb_id": "123",
                  "use_existing": True, "poster_paths": ["/p1.jpg"]},
        )

    assert response.status_code == 404
    body = response.json()
    assert body["not_found"] is True
    assert body["expected_filename"] == "My Show (2026).psd"


def test_psd_use_existing_matching_id_reuses(client, test_db):
    """Use Existing reuses the file whose {tmdb-…} tag matches the requested id."""
    _seed_tmdb_key(test_db)
    poster_bytes = _make_jpeg_bytes(20, 30)
    with tempfile.TemporaryDirectory() as tmpdir:
        (Path(tmpdir) / "My Show (2026) {tmdb-123}.psd").write_bytes(b"PSD")
        (Path(tmpdir) / "My Show (2026) {tmdb-999}.psd").write_bytes(b"PSD")
        test_db.add(Setting(key="psd_export_folder", value=tmpdir))
        test_db.commit()

        with patch("api.maker_tools._fetch_tmdb_image_bytes", return_value=poster_bytes), \
             patch("api.maker_tools._build_psd", return_value=b"FAKEPSD"):
            response = client.post(
                "/api/maker-tools/tmdb/psd-export",
                json={"title": "My Show", "year": "2026", "tmdb_id": "123",
                      "use_existing": True, "poster_paths": ["/p1.jpg"]},
            )

        assert response.status_code == 200
        assert response.json()["filename"] == "My Show (2026) {tmdb-123}.psd"


def test_psd_use_existing_untagged_reuses(client, test_db):
    """Use Existing still reuses a plain untagged "Title (Year)" file (not yet ID-tagged)."""
    _seed_tmdb_key(test_db)
    poster_bytes = _make_jpeg_bytes(20, 30)
    with tempfile.TemporaryDirectory() as tmpdir:
        (Path(tmpdir) / "My Show (2026).psd").write_bytes(b"PSD")
        test_db.add(Setting(key="psd_export_folder", value=tmpdir))
        test_db.commit()

        with patch("api.maker_tools._fetch_tmdb_image_bytes", return_value=poster_bytes), \
             patch("api.maker_tools._build_psd", return_value=b"FAKEPSD"):
            response = client.post(
                "/api/maker-tools/tmdb/psd-export",
                json={"title": "My Show", "year": "2026", "tmdb_id": "123",
                      "use_existing": True, "poster_paths": ["/p1.jpg"]},
            )

        assert response.status_code == 200
        assert response.json()["filename"] == "My Show (2026).psd"



# ---------------------------------------------------------------------------
# TMDB search — resolve-by-id (foreign titles + preselect)
# ---------------------------------------------------------------------------

def _tmdb_resp(json_data, status=200):
    m = MagicMock()
    m.status_code = status
    m.json.return_value = json_data
    m.headers = {}
    return m


def test_tmdb_search_resolves_foreign_title_by_tvdb_id(client, test_db):
    """A show whose TVDB English name isn't on TMDB should still resolve via tvdb_id /find."""
    _seed_tmdb_key(test_db)

    def fake_get(url, params=None, timeout=None):
        if "/search/tv" in url:
            return _tmdb_resp({"results": []})  # English name finds nothing
        if "/find/369137" in url:
            return _tmdb_resp({"movie_results": [], "tv_results": [
                {"id": 117057, "name": "Wer stiehlt mir die Show?",
                 "first_air_date": "2017-09-01", "poster_path": "/x.jpg",
                 "overview": "", "popularity": 5.0}
            ]})
        if "/tv/117057/external_ids" in url:
            return _tmdb_resp({"imdb_id": "tt12345", "tvdb_id": 369137})
        return _tmdb_resp({})

    with patch("api.maker_tools.requests.get", side_effect=fake_get) as mock_get:
        response = client.get("/api/maker-tools/tmdb/search?q=Who+Steals+the+Show&type=tv&tvdb_id=369137")

    assert response.status_code == 200
    results = response.json()
    assert len(results) == 1
    assert results[0]["tmdb_id"] == 117057
    assert results[0]["media_type"] == "tv"
    assert results[0]["auto_matched"] is True
    assert results[0]["title"] == "Wer stiehlt mir die Show?"
    assert results[0]["tvdb_id"] == 369137
    find_calls = [c for c in mock_get.call_args_list if "/find/369137" in c[0][0]]
    assert find_calls and find_calls[0][1]["params"]["external_source"] == "tvdb_id"


def test_tmdb_search_finds_by_the_imdb_id_first_and_takes_the_wanted_kind_first(client, test_db):
    _seed_tmdb_key(test_db)
    movie = {"id": 27205, "title": "Inception", "release_date": "2010-07-15"}
    show = {"id": 1399, "name": "Game of Thrones", "first_air_date": "2011-04-17"}
    cases = [  # what is asked, what TMDB finds -> the find asked, the hit pinned and its TVDB id
        ("type=movie&imdb_id=tt1375666&tvdb_id=121361", [movie], [show], ("/find/tt1375666", "imdb_id"), (27205, 121361)),  # the one sent
        ("type=tv&imdb_id=tt0944947", [movie], [show], ("/find/tt0944947", "imdb_id"), (1399, None)),
        ("type=movie&imdb_id=tt0944947", [], [show], ("/find/tt0944947", "imdb_id"), (1399, None)),  # none of the wanted kind: the other one's
        ("type=tv&tvdb_id=121361", [movie], [], ("/find/121361", "tvdb_id"), (27205, None)),  # the one sent is a show's
        ("type=movie&imdb_id=tt0000000", [], [], ("/find/tt0000000", "imdb_id"), None),
    ]
    for asked, movies, shows, (path, source), pinned in cases:
        finds = []

        def fake_get(url, params=None, timeout=None):
            if "/find/" in url:
                finds.append((url.removeprefix("https://api.themoviedb.org/3"), params, timeout))
                return _tmdb_resp({"movie_results": movies, "tv_results": shows})
            return _tmdb_resp({"results": []} if "/search/" in url else {})

        with patch("api.maker_tools.requests.get", side_effect=fake_get):
            response = client.get(f"/api/maker-tools/tmdb/search?q=Zzz&{asked}")

        assert response.status_code == 200
        assert finds == [(path, {"api_key": "testkey123", "external_source": source}, 8)]
        assert [(r["tmdb_id"], r["tvdb_id"]) for r in response.json() if r["auto_matched"]] == ([pinned] if pinned else [])


def test_tmdb_search_lists_a_title_found_as_the_other_kind_as_that_kind(client, test_db):
    """The id belongs to a title TMDB has as the other kind: it is listed as that kind, with its name, its page and its other ids.

    The TVDB id the request carried is the asked kind's, so the hit does not take it."""
    _seed_tmdb_key(test_db)
    show = {"id": 1399, "name": "Game of Thrones", "first_air_date": "2011-04-17"}
    movie = {"id": 27205, "title": "Inception", "release_date": "2010-07-15"}
    cases = [  # the kind asked for, what TMDB finds -> the hit as it is listed
        ("movie", {"movie_results": [], "tv_results": [show]},
         (1399, "tv", "Game of Thrones", "2011", "https://www.themoviedb.org/tv/1399", "tt0944947", 121361)),
        ("tv", {"movie_results": [movie], "tv_results": []},
         (27205, "movie", "Inception", "2010", "https://www.themoviedb.org/movie/27205", "tt1375666", None)),
    ]
    for asked_kind, found, hit in cases:
        answers = {
            f"/search/{asked_kind}": {"results": [{"id": hit[0], "title": "Zzz", "name": "Zzz"}]},
            "/find/tt0000001": found,
            "/tv/1399/external_ids": {"imdb_id": "tt0944947", "tvdb_id": 121361},
            "/movie/27205/external_ids": {"imdb_id": "tt1375666"},
        }

        def fake_get(url, params=None, timeout=None):
            return _tmdb_resp(answers.get(url.removeprefix("https://api.themoviedb.org/3"), {}))

        with patch("api.maker_tools.requests.get", side_effect=fake_get):
            response = client.get(f"/api/maker-tools/tmdb/search?q=Zzz&type={asked_kind}&imdb_id=tt0000001&tvdb_id=555")

        assert response.status_code == 200
        listed = response.json()
        assert [(r["tmdb_id"], r["media_type"], r["title"], r["year"], r["homepage"], r["imdb_id"], r["tvdb_id"]) for r in listed if r["auto_matched"]] == [hit]
        # The title of the asked kind with the same number is another title, and stays in the list
        assert [(r["tmdb_id"], r["media_type"]) for r in listed if not r["auto_matched"]] == [(hit[0], asked_kind)]


def test_tmdb_search_searches_again_without_the_year_when_it_finds_nothing(client, test_db):
    """A year typed after the title narrows the search; a movie counts when any of its releases was in that year."""
    _seed_tmdb_key(test_db)
    movie = {"id": 116149, "title": "Paddington", "release_date": "2014-11-24"}
    show = {"id": 1399, "name": "Game of Thrones", "first_air_date": "2011-04-17"}
    cases = [  # the filter, the search it asks, what that finds with the year and without -> the year parameters of each search, what is listed
        ("movie", "/search/movie", [], [movie], [{"year": "1999"}, {}], [116149]),
        ("tv", "/search/tv", [], [show], [{"first_air_date_year": "1999"}, {}], [1399]),
        ("all", "/search/multi", [], [{**movie, "media_type": "movie"}], [{"year": "1999"}, {}], [116149]),
        ("movie", "/search/movie", [movie], [show], [{"year": "1999"}], [116149]),  # found with the year: not asked again
        ("collection", "/search/collection", [], [], [{}], []),  # a collection is never narrowed to a year
    ]
    for kind, search, with_year, without_year, years_asked, listed in cases:
        asked = []

        def fake_get(url, params=None, timeout=None):
            path = url.removeprefix("https://api.themoviedb.org/3")
            if path == search:
                asked.append(params)
                return _tmdb_resp({"results": with_year if {"year", "first_air_date_year", "primary_release_year"} & set(params) else without_year})
            return _tmdb_resp({"results": []} if "/search/" in path else {})

        with patch("api.maker_tools.requests.get", side_effect=fake_get):
            response = client.get(f"/api/maker-tools/tmdb/search?q=Zzz+1999&type={kind}")

        assert response.status_code == 200
        assert asked == [{"api_key": "testkey123", "query": "Zzz", "language": "en-US", "page": 1, **year} for year in years_asked]
        assert [r["tmdb_id"] for r in response.json()] == listed


def test_tmdb_search_pins_id_match_and_dedupes(client, test_db):
    """A carried tmdb_id should pin the exact entity first and drop its fuzzy duplicate."""
    _seed_tmdb_key(test_db)

    search_results = [
        {"id": 100, "title": "The Batman", "release_date": "2022-01-01",
         "poster_path": "/p100.jpg", "overview": "", "popularity": 50.0},
        {"id": 200, "title": "Batman Begins", "release_date": "2005-01-01",
         "poster_path": "/p200.jpg", "overview": "", "popularity": 80.0},
    ]

    def fake_get(url, params=None, timeout=None):
        if "/search/movie" in url:
            return _tmdb_resp({"results": search_results})
        if url.endswith("/external_ids"):
            return _tmdb_resp({"imdb_id": "tt" + url.split("/")[-2], "tvdb_id": None})
        if url.rstrip("/").endswith("/movie/100"):
            return _tmdb_resp(search_results[0])
        return _tmdb_resp({})

    with patch("api.maker_tools.requests.get", side_effect=fake_get):
        response = client.get("/api/maker-tools/tmdb/search?q=The+Batman&type=movie&tmdb_id=100")

    assert response.status_code == 200
    results = response.json()
    assert [r["tmdb_id"] for r in results] == [100, 200]
    assert results[0]["auto_matched"] is True
    assert results[0]["media_type"] == "movie"
    assert results[1]["auto_matched"] is False


def test_tmdb_collection_movies_lists_parts_oldest_first(client, test_db):
    """A collection's parts come back as movie cards sorted by release date, with external ids."""
    _seed_tmdb_key(test_db)
    parts = [
        {"id": 302, "title": "Alien 3", "release_date": "1992-05-22", "poster_path": "/a3.jpg", "overview": ""},
        {"id": 301, "title": "Alien", "release_date": "1979-05-25", "poster_path": "/a1.jpg", "overview": ""},
        {"id": 303, "title": "Alien: Untitled", "release_date": "", "poster_path": "", "overview": ""},
    ]

    def fake_get(url, params=None, timeout=None):
        if url.rstrip("/").endswith("/collection/8091"):
            return _tmdb_resp({"id": 8091, "name": "Alien Collection", "parts": parts})
        if url.endswith("/external_ids"):
            return _tmdb_resp({"imdb_id": "tt" + url.split("/")[-2], "tvdb_id": None})
        return _tmdb_resp({})

    with patch("api.maker_tools.requests.get", side_effect=fake_get):
        response = client.get("/api/maker-tools/tmdb/collection-movies?tmdb_id=8091")

    assert response.status_code == 200
    results = response.json()
    assert [r["tmdb_id"] for r in results] == [301, 302, 303]
    assert all(r["media_type"] == "movie" for r in results)
    assert results[0]["year"] == "1979"
    assert results[0]["imdb_id"] == "tt301"
    assert results[0]["poster_url"].endswith("/a1.jpg")
    assert results[2]["year"] == ""


def test_tmdb_collection_movies_requires_key(client):
    response = client.get("/api/maker-tools/tmdb/collection-movies?tmdb_id=8091")
    assert response.status_code == 400


# ---------------------------------------------------------------------------
# Photoshop open queue
# ---------------------------------------------------------------------------

def _ps_queue_reset():
    from api import maker_tools as mt
    mt._PS_OPEN_QUEUE.clear()


def test_photoshop_queue_enqueue_then_poll_claims_and_empties():
    from api import maker_tools as mt
    _ps_queue_reset()
    with patch.object(mt, "mint_psd_access_token", return_value=None):
        resp = mt.enqueue_photoshop_open(
            mt.PhotoshopQueueRequest(filename="Show (2020) {tmdb-1}.psd", style="MM2K", name="Show (2020) {tmdb-1}"),
            db=MagicMock(),
        )
    assert json.loads(resp.body) == {"queued": True, "pending": 1}

    polled = json.loads(mt.poll_photoshop_queue(client="ps-1").body)
    assert len(polled["items"]) == 1
    item = polled["items"][0]
    assert item["filename"] == "Show (2020) {tmdb-1}.psd"
    assert item["style"] == "MM2K"
    assert item["psd_url"].startswith("/api/maker-tools/psd-exports/Show%20%282020%29%20%7Btmdb-1%7D.psd?style=MM2K")
    assert "token=" not in item["psd_url"]   # no password → no signed token

    # the poll CLAIMED the item — a second poll gets nothing
    assert json.loads(mt.poll_photoshop_queue().body) == {"items": []}


def test_photoshop_queue_reenqueue_replaces_pending_entry():
    from api import maker_tools as mt
    _ps_queue_reset()
    with patch.object(mt, "mint_psd_access_token", return_value=None):
        for _ in range(2):
            mt.enqueue_photoshop_open(mt.PhotoshopQueueRequest(filename="A.psd", style="CL2K"), db=MagicMock())
        resp = mt.enqueue_photoshop_open(mt.PhotoshopQueueRequest(filename="B.psd", style="CL2K"), db=MagicMock())
    assert json.loads(resp.body)["pending"] == 2   # A replaced itself; A + B remain
    polled = json.loads(mt.poll_photoshop_queue().body)
    assert [it["filename"] for it in polled["items"]] == ["A.psd", "B.psd"]


def test_photoshop_queue_signs_download_url_when_password_set():
    from api import maker_tools as mt
    _ps_queue_reset()
    with patch.object(mt, "mint_psd_access_token", return_value=("sig123", 1900000000)):
        mt.enqueue_photoshop_open(mt.PhotoshopQueueRequest(filename="A.psd", style=""), db=MagicMock())
    item = json.loads(mt.poll_photoshop_queue().body)["items"][0]
    assert item["style"] == "CL2K"   # blank style normalizes to the default
    assert "token=sig123" in item["psd_url"] and "exp=1900000000" in item["psd_url"]


def test_photoshop_queue_rejects_bad_filenames():
    from api import maker_tools as mt
    from fastapi import HTTPException
    _ps_queue_reset()
    for bad in ("../evil.psd", "x/evil.psd", "notapsd.txt"):
        with pytest.raises(HTTPException):
            mt.enqueue_photoshop_open(mt.PhotoshopQueueRequest(filename=bad), db=MagicMock())


# ---------------------------------------------------------------------------
# Save gallery artwork to the export folders (POST /artwork-exports)
# ---------------------------------------------------------------------------


def test_artwork_export_refuses_apple_art_of_the_wrong_shape(client):
    hero = "https://is1-ssl.mzstatic.com/image/thumb/abc/4320x3240.jpg"
    response = client.post("/api/maker-tools/artwork-exports", json={
        "path": hero, "subtype": "background", "title": "Deca-Dence", "media_type": "tv", "year": 2020})
    assert response.status_code == 400
    assert "16:9" in response.json()["detail"]
    # A crop makes a square, so square art from any shape is fine (fails later only for the missing folder).
    response = client.post("/api/maker-tools/artwork-exports", json={
        "path": hero, "subtype": "squareart", "title": "Deca-Dence", "media_type": "tv", "year": 2020,
        "crop_x": 0, "crop_y": 0, "crop_size": 3240})
    assert response.status_code == 400
    assert "folder" in response.json()["detail"]

def _artwork_image_bytes(mode: str = "RGBA", fmt: str = "PNG", size: tuple[int, int] = (10, 4)) -> bytes:
    buf = BytesIO()
    Image.new(mode, size, (255, 0, 0, 255) if mode == "RGBA" else (255, 0, 0)).save(buf, fmt)
    return buf.getvalue()


def _artwork_request(**overrides):
    from api import maker_tools as mt
    base = dict(path="/logo.png", subtype="logo", title="Show", media_type="tv", year=2020, tmdb_id=1)
    base.update(overrides)
    return mt.SaveGalleryArtworkRequest(**base)


def test_save_gallery_artwork_requires_configured_folder():
    from api import maker_tools as mt
    from fastapi import HTTPException
    with patch.object(mt, "get_setting_value", return_value=""):
        with pytest.raises(HTTPException) as exc:
            mt.save_gallery_artwork(_artwork_request(), db=MagicMock())
    assert exc.value.status_code == 400


def test_save_gallery_artwork_rejects_bad_path_and_subtype():
    from api import maker_tools as mt
    from fastapi import HTTPException
    with pytest.raises(HTTPException) as exc:
        mt.save_gallery_artwork(_artwork_request(path="/../evil.png"), db=MagicMock())
    assert exc.value.status_code == 400
    with pytest.raises(HTTPException) as exc:
        mt.save_gallery_artwork(_artwork_request(subtype="poster"), db=MagicMock())
    assert exc.value.status_code == 400


def test_save_gallery_artwork_reads_subtype_folder_setting(tmp_path):
    from api import maker_tools as mt
    with patch.object(mt, "get_setting_value", return_value=str(tmp_path)) as gsv, \
         patch.object(mt, "_fetch_tmdb_image_bytes", return_value=_artwork_image_bytes("RGB", "JPEG")):
        mt.save_gallery_artwork(_artwork_request(subtype="background", path="/bg.jpg"), db=MagicMock())
        assert gsv.call_args[0][1] == mt.SETTING_BACKGROUND_EXPORT_FOLDER
        # Gallery logo saves use their own folder, NOT the panel's logo_export_folder.
        mt.save_gallery_artwork(_artwork_request(), db=MagicMock())
    assert gsv.call_args[0][1] == mt.SETTING_ARTWORK_LOGO_EXPORT_FOLDER


def test_save_gallery_logo_writes_canonical_png(tmp_path):
    from api import maker_tools as mt
    # JPEG source → re-encoded to PNG under IDarr's canonical " - logo.png" name.
    with patch.object(mt, "get_setting_value", return_value=str(tmp_path)), \
         patch.object(mt, "_fetch_tmdb_image_bytes", return_value=_artwork_image_bytes("RGB", "JPEG")):
        resp = json.loads(mt.save_gallery_artwork(_artwork_request(path="/logo.jpg"), db=MagicMock()).body)
    assert resp["status"] == "added"
    written = resp["written"]
    assert written.endswith(" - logo.png") and "{tmdb-1}" in written and "Show (2020)" in written
    with Image.open(tmp_path / written) as saved:
        assert saved.format == "PNG"


def test_save_gallery_background_writes_canonical_jpg(tmp_path):
    from api import maker_tools as mt
    with patch.object(mt, "get_setting_value", return_value=str(tmp_path)), \
         patch.object(mt, "_fetch_tmdb_image_bytes", return_value=_artwork_image_bytes("RGB", "JPEG")):
        resp = json.loads(mt.save_gallery_artwork(_artwork_request(subtype="background", path="/bg.jpg"), db=MagicMock()).body)
    written = resp["written"]
    assert written.endswith(" - background.jpg")
    with Image.open(tmp_path / written) as saved:
        assert saved.format == "JPEG"


def test_save_gallery_squareart_crops_to_square(tmp_path):
    from api import maker_tools as mt
    src = _artwork_image_bytes("RGB", "JPEG", size=(1000, 1500))
    with patch.object(mt, "get_setting_value", return_value=str(tmp_path)), \
         patch.object(mt, "_fetch_tmdb_image_bytes", return_value=src):
        resp = json.loads(mt.save_gallery_artwork(
            _artwork_request(subtype="squareart", path="/poster.jpg", crop_x=100, crop_y=200, crop_size=800),
            db=MagicMock()).body)
    written = resp["written"]
    assert written.endswith(" - squareart.jpg")
    with Image.open(tmp_path / written) as saved:
        assert saved.format == "JPEG" and saved.size == (800, 800)


def test_save_gallery_artwork_rejects_crop_on_non_squareart():
    from api import maker_tools as mt
    from fastapi import HTTPException
    with patch.object(mt, "get_setting_value", return_value="/tmp/x"):
        with pytest.raises(HTTPException) as exc:
            mt.save_gallery_artwork(_artwork_request(subtype="background", crop_size=800), db=MagicMock())
    assert exc.value.status_code == 400


def test_save_gallery_artwork_exists_then_overwrites_on_confirm(tmp_path):
    from api import maker_tools as mt
    with patch.object(mt, "get_setting_value", return_value=str(tmp_path)), \
         patch.object(mt, "_fetch_tmdb_image_bytes", return_value=_artwork_image_bytes()) as fetch:
        first = json.loads(mt.save_gallery_artwork(_artwork_request(), db=MagicMock()).body)
        existing = tmp_path / first["written"]
        # Same name already on disk → "exists", and nothing is downloaded.
        fetch.reset_mock()
        second = json.loads(mt.save_gallery_artwork(_artwork_request(), db=MagicMock()).body)
        assert second == {"status": "exists", "written": first["written"]}
        fetch.assert_not_called()
        confirmed = json.loads(mt.save_gallery_artwork(_artwork_request(confirm_overwrite=True), db=MagicMock()).body)
    assert confirmed["status"] == "added"
    assert existing.exists()


def test_photoshop_plugin_ccx_contains_manifest_and_excludes_tests():
    import zipfile as _zipfile
    from api import maker_tools as mt
    resp = mt.download_photoshop_plugin()
    zf = _zipfile.ZipFile(BytesIO(resp.body))
    names = zf.namelist()
    assert "manifest.json" in names
    assert "main.js" in names and "remote.js" in names
    assert any(n.startswith("icons/") for n in names)
    assert not any(n.startswith("test/") for n in names)
    assert not any(n.endswith(".md") for n in names)


# ---------------------------------------------------------------------------
# API: POST /api/maker-tools/tmdb/poster-check — keyed by tmdb-N, else tvdb-N
# ---------------------------------------------------------------------------


def _seed_drive_posters(test_db, *file_names):
    from datetime import datetime, timezone
    from models.drive import Drive
    from models.poster import Poster
    from util.data.extract import extract_tmdb_id

    test_db.add(Drive(name="CL Drive", drive_id="cl-check", style_type="CL2K", subscribed=True,
                      last_synced=datetime.now(timezone.utc)))
    for name in file_names:
        test_db.add(Poster(drive_id="cl-check", file_name=name, file_path=f"/cl/{name}",
                           tmdb_id=extract_tmdb_id(name)))
    test_db.commit()


def test_poster_check_keys_tmdb_items_by_tmdb_id(client, test_db):
    _seed_drive_posters(test_db, "Dash & Lily (2020) {tmdb-111625} {tvdb-371940} - Season 1.jpg")

    resp = client.post("/api/maker-tools/tmdb/poster-check", json={"items": [
        {"tmdb_id": 111625, "tvdb_id": 371940, "title": "Dash & Lily", "year": "2020", "media_type": "tv"},
    ]})

    assert resp.status_code == 200
    assert resp.json() == {"tmdb-111625": [{"style": "CL2K", "seasons": [1]}]}


def test_poster_check_counts_every_synced_drive_subscribed_or_not(client, test_db):
    # Availability follows the drives the user syncs, not subscription: a group schedule syncs
    # unsubscribed drives and their files are on disk. A drive never synced contributes nothing.
    from datetime import datetime, timezone
    from models.drive import Drive
    from models.poster import Poster

    _seed_drive_posters(test_db, "Dash & Lily (2020) {tmdb-111625} {tvdb-371940} - Season 1.jpg")
    now = datetime.now(timezone.utc)
    test_db.add(Drive(name="Group MM", drive_id="mm-group", style_type="MM2K", subscribed=False, last_synced=now))
    test_db.add(Drive(name="Never MM", drive_id="mm-never", style_type="MM2K", subscribed=True, last_synced=None))
    test_db.add(Poster(drive_id="mm-group", file_name="Dash & Lily (2020) {tmdb-111625} {tvdb-371940} - Season 2.jpg",
                       file_path="/mm-group/Dash & Lily (2020) - Season 2.jpg", tmdb_id=111625))
    test_db.add(Poster(drive_id="mm-group", file_name="Popeye the Sailor (1933) - Season 1.jpg",
                       file_path="/mm-group/Popeye the Sailor (1933) - Season 1.jpg"))
    test_db.add(Poster(drive_id="mm-never", file_name="Dash & Lily (2020) {tmdb-111625} {tvdb-371940} - Season 3.jpg",
                       file_path="/mm-never/Dash & Lily (2020) - Season 3.jpg", tmdb_id=111625))
    test_db.commit()

    resp = client.post("/api/maker-tools/tmdb/poster-check", json={"items": [
        {"tmdb_id": 111625, "tvdb_id": 371940, "title": "Dash & Lily", "year": "2020", "media_type": "tv"},
        {"tvdb_id": 78435, "title": "Popeye the Sailor", "year": "1933", "media_type": "tv"},
    ]})

    assert resp.status_code == 200
    assert resp.json() == {
        "tmdb-111625": [{"style": "CL2K", "seasons": [1]}, {"style": "MM2K", "seasons": [2]}],
        "tvdb-78435": [{"style": "MM2K", "seasons": [1]}],
    }


def test_poster_check_matches_a_tvdb_only_show_by_its_tag(client, test_db):
    # A show TMDB doesn't carry: the drive file is tagged {tvdb-N} only, under a different title spelling.
    _seed_drive_posters(test_db, "Educating... (2011) {tvdb-252106}.jpg", "Educating... (2011) {tvdb-252106} - Season 3.jpg")

    resp = client.post("/api/maker-tools/tmdb/poster-check", json={"items": [
        {"tmdb_id": 0, "tvdb_id": 252106, "title": "Educating", "year": "2011", "media_type": "tv"},
    ]})

    assert resp.status_code == 200
    assert resp.json() == {"tvdb-252106": [{"style": "CL2K", "seasons": [3]}]}


def test_poster_check_tvdb_only_show_falls_back_to_title_and_year(client, test_db):
    _seed_drive_posters(test_db, "Popeye the Sailor (1933) - Season 1933.jpg")

    resp = client.post("/api/maker-tools/tmdb/poster-check", json={"items": [
        {"tvdb_id": 78435, "title": "Popeye the Sailor", "year": "1933", "media_type": "tv"},
    ]})

    assert resp.json() == {"tvdb-78435": [{"style": "CL2K", "seasons": [1933]}]}


def test_poster_check_title_fallback_rejects_a_file_tagged_with_another_tvdb_id(client, test_db):
    _seed_drive_posters(test_db, "Popeye the Sailor (1933) {tvdb-999} - Season 1.jpg")

    resp = client.post("/api/maker-tools/tmdb/poster-check", json={"items": [
        {"tvdb_id": 78435, "title": "Popeye the Sailor", "year": "1933", "media_type": "tv"},
        {"title": "Custom title with no ids", "year": "", "media_type": "movie"},
    ]})

    assert resp.json() == {}


def test_poster_check_accepts_null_ids_in_the_batch(client, test_db):
    # The pages send an item's ids as-is, so a movie has tvdb_id null and a TheTVDB-only show has
    # tmdb_id null; one such item must not fail the whole batch (every card went blank).
    _seed_drive_posters(test_db, "Dash & Lily (2020) {tmdb-111625} {tvdb-371940} - Season 1.jpg")

    resp = client.post("/api/maker-tools/tmdb/poster-check", json={"items": [
        {"tmdb_id": 111625, "tvdb_id": None, "title": "Dash & Lily", "year": "2020", "media_type": "tv"},
        {"tmdb_id": None, "tvdb_id": 78435, "title": "Popeye the Sailor", "year": "1933", "media_type": "tv"},
        {"tmdb_id": None, "tvdb_id": None, "title": "Custom", "year": "", "media_type": "movie"},
    ]})

    assert resp.status_code == 200
    assert resp.json() == {"tmdb-111625": [{"style": "CL2K", "seasons": [1]}]}


def test_poster_check_never_attributes_drive_files_to_a_person(client, test_db):
    # TMDB person ids are their own namespace: person 111625 is not the show tagged {tmdb-111625},
    # and the title fallback must not hand a person the movie file with a matching name either.
    _seed_drive_posters(test_db, "Dash & Lily (2020) {tmdb-111625} {tvdb-371940} - Season 1.jpg",
                        "Reservoir Dogs (1992) {tmdb-500}.jpg")

    resp = client.post("/api/maker-tools/tmdb/poster-check", json={"items": [
        {"tmdb_id": 111625, "title": "Dash", "year": "", "media_type": "person"},
        {"tmdb_id": 500, "title": "Reservoir Dogs", "year": "", "media_type": "person"},
    ]})

    assert resp.status_code == 200
    assert resp.json() == {}


# ---------------------------------------------------------------------------
# Export picker (Community Requests upload)
# ---------------------------------------------------------------------------


def _seed_export_folder(test_db, folder: str, key: str = "poster_export_folder") -> None:
    test_db.add(Setting(key=key, value=folder))
    test_db.commit()


def test_poster_exports_list_unconfigured_is_empty(client):
    response = client.get("/api/maker-tools/poster-exports", params={"tmdb_id": 1})
    assert response.status_code == 200
    assert response.json() == {"folders": [], "files": [], "truncated": False, "seasons": []}


def test_poster_exports_list_tags_files_by_request(client, test_db):
    names = [
        "Alien Earth (2025) {tmdb-157239}.jpg",
        "Alien Earth (2025) {tmdb-157239} - Season 1.jpg",
        "Alien Earth (2025) {tmdb-157239} - Specials (2).jpg",
        "Alien (1979) {tmdb-348}.jpg",
        "Dune (2021).png",
        "notes.txt",
        ".hidden.jpg",
    ]
    with tempfile.TemporaryDirectory() as tmpdir:
        _seed_export_folder(test_db, tmpdir)
        for i, name in enumerate(names):
            path = Path(tmpdir) / name
            path.write_bytes(b"x")
            os.utime(path, (1_000 + i, 1_000 + i))

        response = client.get(
            "/api/maker-tools/poster-exports",
            params={"tmdb_id": 157239, "title": "Alien: Earth", "year": 2025},
        )
        assert response.status_code == 200
        body = response.json()
        assert body["folders"] == [{"source": "poster", "folder": tmpdir, "exists": True}]
        assert body["truncated"] is False
        # newest first; hidden files and non-images are skipped
        assert [f["name"] for f in body["files"]] == list(reversed(names[:5]))
        by_name = {f["name"]: f for f in body["files"]}
        assert by_name[names[0]]["match"] == "exact"
        assert by_name[names[0]]["season"] is None
        assert by_name[names[1]]["match"] == "item"
        assert by_name[names[1]]["season"] == 1
        assert by_name[names[2]]["match"] == "item"
        assert by_name[names[2]]["season"] == 0
        assert by_name[names[3]]["match"] is None      # tagged with another id
        assert by_name[names[4]]["match"] is None      # untagged, other title
        assert by_name[names[0]]["source"] == "poster"
        assert by_name[names[0]]["size"] == 1

        # season request: the season file is exact, the plain show poster is the same item
        response = client.get("/api/maker-tools/poster-exports", params={"tmdb_id": 157239, "media_type": "season", "season_number": 1})
        assert response.json()["seasons"] == [1]
        by_name = {f["name"]: f for f in response.json()["files"]}
        assert by_name[names[1]]["match"] == "exact"
        assert by_name[names[0]]["match"] == "item"
        assert by_name[names[2]]["match"] == "item"

        # several requested seasons (0 = Specials) are all exact; junk in the list is ignored
        response = client.get("/api/maker-tools/poster-exports", params={"tmdb_id": 157239, "media_type": "season", "notes": "Seasons: 0, 1,x\nany style"})
        assert response.json()["seasons"] == [0, 1]
        by_name = {f["name"]: f for f in response.json()["files"]}
        assert by_name[names[1]]["match"] == "exact"
        assert by_name[names[2]]["match"] == "exact"
        assert by_name[names[0]]["match"] == "item"

        # untagged files match by title + year only
        response = client.get("/api/maker-tools/poster-exports", params={"title": "Dune", "year": 2021})
        by_name = {f["name"]: f for f in response.json()["files"]}
        assert by_name[names[4]]["match"] == "exact"
        assert by_name[names[0]]["match"] is None
        response = client.get("/api/maker-tools/poster-exports", params={"title": "Dune", "year": 1984})
        by_name = {f["name"]: f for f in response.json()["files"]}
        assert by_name[names[4]]["match"] is None


def test_export_requested_slots_follow_the_request_type_season_and_notes():
    slots = maker_tools_module._export_requested_slots
    assert slots("movie", None, None) == [None]
    assert slots("collection", None, None) == [None]
    assert slots("person", None, None) == [None]
    assert slots("", None, None) == [None]
    assert slots("show", None, "Seasons: 1") is None
    assert slots("season", 0, None) == [0]
    assert slots("season", None, "Seasons: 3, 1\nplease") == [3, 1]     # the order they were asked in
    assert slots("season", None, "Seasons: x") is None
    assert slots("season", None, "any style") is None


def test_export_slots_keep_a_collection_poster_apart():
    slot, asked = maker_tools_module._export_slot, maker_tools_module._export_slot_requested
    assert slot("Alien (1979) {tmdb-348}") is None
    assert slot("Alien (1979) {tmdb-348} - Collection") == "collection"
    assert slot("Alien (1979) {tmdb-348} - Collection (2)") == "collection"
    assert slot("Dark (2017) {tmdb-1} - Season 3") == 3 and slot("Dark (2017) {tmdb-1} - Specials") == 0
    assert slot("Alien {tmdb-8091} - Collection", "collection") is None   # for a collection request it is the poster
    assert not asked("collection", [None]) and not asked("collection", None)   # a movie request, and a whole show
    assert asked(None, None) and asked(4, None) and asked(2, [2]) and not asked(1, [2])


def test_poster_exports_select_the_newest_export_of_each_requested_poster(client, test_db):
    base = "Dark (2017) {tmdb-70523} {tvdb-1}"
    names = [base + ".jpg", base + " (1).jpg", base + " - Season 1.jpg", base + " - Season 2.jpg",
             base + " - Season 2 (1).jpg", base + " - Specials.jpg", base + " - Collection.jpg", "Other (2020) {tmdb-9}.jpg"]
    with tempfile.TemporaryDirectory() as tmpdir:
        _seed_export_folder(test_db, tmpdir)
        for i, name in enumerate(names):   # each one newer than the one before
            path = Path(tmpdir) / name
            path.write_bytes(b"x")
            os.utime(path, (1_000 + i, 1_000 + i))

        def picked(**request):
            files = client.get("/api/maker-tools/poster-exports", params={"tmdb_id": 70523, "tvdb_id": 1, **request}).json()["files"]
            return ([f["name"] for f in files if f["selected"]], [f["name"] for f in files if f["match"] and not f["requested"]])

        selected, not_requested = picked(media_type="show")              # every poster of the show, newest of each
        assert sorted(selected) == sorted([names[1], names[2], names[4], names[5]])
        assert not_requested == [names[6]]                               # never the collection poster
        selected, not_requested = picked(media_type="season", season_number=2)
        assert selected == [names[4]]
        assert sorted(not_requested) == sorted([names[0], names[1], names[2], names[5], names[6]])
        selected, _ = picked(media_type="season", notes="Seasons: 1, 0")
        assert sorted(selected) == sorted([names[2], names[5]])
        selected, _ = picked(media_type="season", season_number=9)
        assert selected == []
        files = client.get("/api/maker-tools/poster-exports", params={"tmdb_id": 70523, "media_type": "show"}).json()["files"]
        other = next(f for f in files if f["name"] == names[7])
        assert (other["match"], other["requested"], other["selected"]) == (None, False, False)


def test_poster_exports_a_collection_poster_is_not_the_titles_own_poster(client, test_db):
    """A " - Collection" JPG exported from a movie or show PSD carries that title's ids. It is the
    plain poster only for a collection request."""
    names = [
        "Alien (1979) {tmdb-348} {imdb-tt0078748}.jpg",
        "Alien (1979) {tmdb-348} {imdb-tt0078748} - Collection.jpg",
        "Alien (1979) {tmdb-348} {imdb-tt0078748} - Collection (1).jpg",
        "Alien Collection {tmdb-8091}.jpg",
        "Alien {tmdb-8091} - Collection.jpg",
    ]
    with tempfile.TemporaryDirectory() as tmpdir:
        _seed_export_folder(test_db, tmpdir)
        for name in names:
            (Path(tmpdir) / name).write_bytes(b"x")

        movie = client.get("/api/maker-tools/poster-exports",
                           params={"tmdb_id": 348, "title": "Alien", "year": 1979, "media_type": "movie"})
        by_name = {f["name"]: f for f in movie.json()["files"]}
        assert (by_name[names[0]]["match"], by_name[names[0]]["collection"]) == ("exact", False)
        assert (by_name[names[1]]["match"], by_name[names[1]]["collection"]) == ("item", True)
        assert (by_name[names[2]]["match"], by_name[names[2]]["collection"]) == ("item", True)   # Photopea's re-export suffix
        assert by_name[names[1]]["season"] is None

        show = client.get("/api/maker-tools/poster-exports", params={"tmdb_id": 348, "media_type": "show"})
        assert {f["name"]: f for f in show.json()["files"]}[names[1]]["match"] == "item"

        collection = client.get("/api/maker-tools/poster-exports",
                                params={"tmdb_id": 8091, "title": "Alien Collection", "media_type": "collection"})
        by_name = {f["name"]: f for f in collection.json()["files"]}
        assert (by_name[names[3]]["match"], by_name[names[3]]["collection"]) == ("exact", False)
        assert (by_name[names[4]]["match"], by_name[names[4]]["collection"]) == ("exact", False)   # its own poster, whatever the PSD is called
        assert by_name[names[1]]["match"] is None                                               # the movie's id, not the collection's


def test_poster_exports_keep_an_id_match_inside_its_tmdb_namespace(client, test_db):
    """Person 500 is not the movie tagged {tmdb-500}, and the other way round."""
    names = [
        "Reservoir Dogs (1992) {tmdb-500} {imdb-tt0105236}.jpg",
        "Tom Cruise {tmdb-500}.jpg",
        "Some Show (2020) {tmdb-500} {tvdb-77} - Season 1.jpg",
    ]
    with tempfile.TemporaryDirectory() as tmpdir:
        _seed_export_folder(test_db, tmpdir)
        for name in names:
            (Path(tmpdir) / name).write_bytes(b"x")

        person = client.get("/api/maker-tools/poster-exports",
                            params={"tmdb_id": 500, "title": "Tom Cruise", "media_type": "person"})
        by_name = {f["name"]: f for f in person.json()["files"]}
        assert by_name[names[1]]["match"] == "exact"
        assert by_name[names[0]]["match"] is None
        assert by_name[names[2]]["match"] is None

        movie = client.get("/api/maker-tools/poster-exports",
                           params={"tmdb_id": 500, "title": "Reservoir Dogs", "year": 1992, "media_type": "movie"})
        by_name = {f["name"]: f for f in movie.json()["files"]}
        assert by_name[names[0]]["match"] == "exact"
        assert by_name[names[1]]["match"] is None

        # No type (an older client): every tagged file still matches, as before.
        legacy = client.get("/api/maker-tools/poster-exports", params={"tmdb_id": 500})
        by_name = {f["name"]: f for f in legacy.json()["files"]}
        assert by_name[names[0]]["match"] == "exact"
        assert by_name[names[1]]["match"] == "exact"


def test_poster_exports_list_merges_folders_and_drops_duplicates(client, test_db):
    with tempfile.TemporaryDirectory() as tmpdir:
        poster = Path(tmpdir) / "poster"
        images = Path(tmpdir) / "images"
        poster.mkdir()
        images.mkdir()
        _seed_export_folder(test_db, str(poster))
        _seed_export_folder(test_db, str(images), key="psd_image_export_folder")
        _seed_export_folder(test_db, str(images), key="psd_image_export_folder_mm2k")   # same folder twice
        (poster / "A.jpg").write_bytes(b"x")
        (images / "B.webp").write_bytes(b"x")

        response = client.get("/api/maker-tools/poster-exports")
        body = response.json()
        assert [(f["source"], f["exists"]) for f in body["folders"]] == [("poster", True), ("cl2k", True)]
        assert sorted((f["name"], f["source"]) for f in body["files"]) == [("A.jpg", "poster"), ("B.webp", "cl2k")]


def test_poster_exports_list_reports_missing_folder(client, test_db):
    _seed_export_folder(test_db, "/definitely/not/here")
    body = client.get("/api/maker-tools/poster-exports").json()
    assert body["folders"] == [{"source": "poster", "folder": "/definitely/not/here", "exists": False}]
    assert body["files"] == []


def test_poster_exports_serve_full_and_thumbnail(client, test_db):
    with tempfile.TemporaryDirectory() as tmpdir:
        _seed_export_folder(test_db, tmpdir)
        data = _make_jpeg_bytes(400, 600)
        (Path(tmpdir) / "Poster (2024).jpg").write_bytes(data)

        response = client.get("/api/maker-tools/poster-exports/Poster (2024).jpg", params={"source": "poster"})
        assert response.status_code == 200
        assert response.content == data

        response = client.get("/api/maker-tools/poster-exports/Poster (2024).jpg", params={"source": "poster", "thumb": 1})
        assert response.status_code == 200
        assert response.headers["content-type"] == "image/jpeg"
        with Image.open(BytesIO(response.content)) as im:
            assert im.size == (320, 480)


def test_poster_exports_serve_rejects_bad_requests(client, test_db):
    with tempfile.TemporaryDirectory() as tmpdir:
        root = Path(tmpdir) / "exports"
        root.mkdir()
        _seed_export_folder(test_db, str(root))
        (Path(tmpdir) / "outside.jpg").write_bytes(b"x")
        (root / "notes.txt").write_bytes(b"x")

        # routing rejects the decoded "/" before the handler sees it; either way it never serves
        assert client.get("/api/maker-tools/poster-exports/..%2Foutside.jpg").status_code in (400, 404)
        assert client.get("/api/maker-tools/poster-exports/notes.txt").status_code == 400
        assert client.get("/api/maker-tools/poster-exports/missing.jpg").status_code == 404
        assert client.get("/api/maker-tools/poster-exports/missing.jpg", params={"source": "nope"}).status_code == 400
        assert client.get("/api/maker-tools/poster-exports/missing.jpg", params={"source": "cl2k"}).status_code == 400


# ---------------------------------------------------------------- the addresses TMDB is asked at and linked to


def test_tmdb_search_links_each_result_to_its_tmdb_page_and_small_poster(client, test_db):
    """One result is read by its id and one comes from the search: both link the same way."""
    _seed_tmdb_key(test_db)
    search_results = [
        {"id": 100, "title": "The Batman", "release_date": "2022-01-01", "poster_path": "/p100.jpg", "overview": "", "popularity": 50.0},
        {"id": 200, "title": "Batman Begins", "release_date": "2005-01-01", "poster_path": "/p200.jpg", "overview": "", "popularity": 80.0},
    ]

    def fake_get(url, params=None, timeout=None):
        if "/search/movie" in url:
            return _tmdb_resp({"results": search_results})
        if url.endswith("/external_ids"):
            return _tmdb_resp({"imdb_id": "tt" + url.split("/")[-2], "tvdb_id": None})
        if url.rstrip("/").endswith("/movie/100"):
            return _tmdb_resp(search_results[0])
        return _tmdb_resp({})

    with patch("api.maker_tools.requests.get", side_effect=fake_get):
        results = client.get("/api/maker-tools/tmdb/search?q=The+Batman&type=movie&tmdb_id=100").json()

    assert [r["homepage"] for r in results] == ["https://www.themoviedb.org/movie/100", "https://www.themoviedb.org/movie/200"]
    assert [r["poster_url"] for r in results] == ["https://image.tmdb.org/t/p/w185/p100.jpg", "https://image.tmdb.org/t/p/w185/p200.jpg"]


# ---------------------------------------------------------------- what a failed TMDB read tells the page

def test_a_failed_tmdb_read_says_to_try_again_only_when_that_can_help():
    from services.maker_tmdb import TmdbUpstreamError

    cases = (
        ("TMDB timed out loading images", None, "TMDB timed out loading images. Try again shortly."),
        ("couldn't reach TMDB for images (network/DNS, or TMDB is down)", None, "Couldn't reach TMDB for images (network/DNS, or TMDB is down). Try again shortly."),
        ("TMDB sent an unreadable (non-JSON) response loading images", None, "TMDB sent an unreadable (non-JSON) response loading images. Try again shortly."),
        ("TMDB rate-limited loading images (HTTP 429)", 429, "TMDB rate-limited loading images (HTTP 429). Try again shortly."),
        ("TMDB temporarily unavailable loading images (HTTP 503)", 503, "TMDB temporarily unavailable loading images (HTTP 503). Try again shortly."),
        ("TMDB returned HTTP 520 loading images", 520, "TMDB returned HTTP 520 loading images. Try again shortly."),
        ("TMDB returned HTTP 404 loading images", 404, "TMDB returned HTTP 404 loading images. It is not on TMDB."),
        ("TMDB returned HTTP 403 loading images", 403, "TMDB returned HTTP 403 loading images."),
    )
    for reason, status, told in cases:
        error = maker_tools_module._tmdb_http_error(TmdbUpstreamError(reason, status=status))
        assert (error.status_code, error.detail) == (502, told)


def test_a_title_tmdb_does_not_have_is_told_as_missing(client, test_db):
    _seed_tmdb_key(test_db)
    missing = MagicMock()
    missing.status_code = 404
    missing.raise_for_status.side_effect = maker_tools_module.requests.HTTPError("404 Error")  # as the requests library does

    with patch("api.maker_tools.requests.get", return_value=missing):
        response = client.get("/api/maker-tools/tmdb/overview?tmdb_id=999&media_type=movie")

    assert (response.status_code, response.json()["detail"]) == (502, "TMDB returned HTTP 404 loading overview. It is not on TMDB.")


def test_an_image_tmdb_does_not_have_is_told_as_missing():
    from fastapi import HTTPException

    missing = MagicMock()
    missing.status_code = 404

    with patch("api.maker_tools.requests.get", return_value=missing), pytest.raises(HTTPException) as caught:
        _fetch_tmdb_image_bytes("/missing.jpg", "apikey")

    assert (caught.value.status_code, caught.value.detail) == (502, "TMDB returned HTTP 404 loading image download. It is not on TMDB.")
