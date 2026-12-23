"""The maker tools' PSD: lays posters, backdrops and logos into a template, or a blank canvas, as layers."""
from io import BytesIO
from pathlib import Path

from PIL import Image

from core.logging import LogTags, log_debug, log_info, log_warning


class PsdToolsMissing(Exception):
    """psd-tools is not installed, so no PSD can be built."""


def _measure_logo_density(logo_pil: Image.Image) -> float:
    """Ratio of non-transparent pixels to total pixels, via the alpha histogram
    (256 bins — fast, no numpy). Drives the sparse/dense sizing adjustments."""
    alpha_hist = logo_pil.split()[3].histogram()
    non_transparent = sum(alpha_hist[11:])  # alpha > 10 = effectively visible
    total_pixels = logo_pil.width * logo_pil.height
    return non_transparent / total_pixels if total_pixels > 0 else 1.0


def compute_logo_geometry(src_w: int, src_h: int, canvas_w: int, canvas_h: int, density: float) -> tuple[int, int, int, int]:
    """Size + place a logo with the Maker Tools formula. Returns (w, h, left, top) in
    canvas pixels: centered horizontally, bottom-anchored at 1352.13px @ 1500h.
    The Photopea plugin's Place Logo button mirrors this in JS — keep them in sync."""
    is_sparse_logo = density < 0.30   # thin/wispy logos → size up
    is_dense_logo  = density > 0.60   # solid/filled logos → tighter height, mild width reduction

    # Placement constants (reference canvas 1000×1500)
    logo_bottom = round(canvas_h * (1352.13 / 1500))   # bottom edge at 1352.13px @ 1500h
    max_logo_top = round(canvas_h * (1100.0 / 1500))   # top must not exceed 1100px @ 1500h
    max_logo_h = logo_bottom - max_logo_top             # = 252px @ 1500h
    max_logo_w = round(canvas_w * (800.0 / 1000))      # hard cap 800px @ 1000w

    # Smooth continuous formula: taller/squarer logos get narrower targets.
    # Ceiling scales with source pixel area (size bucket):
    #   small  (<200K px, e.g. 788×131 banner)  → ceiling 0.85: banner logos fill more canvas
    #   medium (200K–1.5M px, most logos)        → ceiling 0.84: standard
    #   large  (>1.5M px, e.g. 4080×921)         → ceiling 0.93: high-res logos downscale cleanly
    _logo_px = src_w * src_h
    if _logo_px < 200_000:
        _ceiling, _size_label = 0.85, "small"
    elif _logo_px > 1_500_000:
        _ceiling, _size_label = 0.93, "large"
    else:
        _ceiling, _size_label = 0.84, "medium"
    projected_h_at_max = src_h * (max_logo_w / src_w)
    _ref_h = canvas_w * (90.0 / 1000)
    _clamped_ph = max(projected_h_at_max, _ref_h)
    _target_ratio = _ceiling * (_ref_h / _clamped_ph) ** 0.40
    # Floor scales with density so denser logos get a slightly higher minimum width.
    _density_floor = 0.58 + max(0.0, density - 0.30) * 0.10
    target_logo_w = round(canvas_w * max(_density_floor, min(_ceiling, _target_ratio)))
    log_debug(LogTags.API, f"Logo sizing:  proj_h={projected_h_at_max:.0f}px  floor={_density_floor:.3f}  ceiling={_ceiling:.2f} ({_size_label})  base_target_w={target_logo_w}px ({target_logo_w/canvas_w*100:.1f}%)")

    # Scale: aim for target width, clamp by max height, cap by max width.
    # Logos wider than 600px (at 1000w reference) get a tighter 225px height cap.
    wide_threshold = round(canvas_w * (600.0 / 1000))
    effective_max_h = round(canvas_h * (225.0 / 1500)) if target_logo_w > wide_threshold else max_logo_h

    # Apply density adjustments
    if is_sparse_logo:
        # More transparent → more boost. Linear: 0% at threshold (0.30) → +15% at density 0.
        t = (0.30 - density) / 0.30
        density_mult = 1.0 + (t * 0.15)
        target_logo_w = min(round(target_logo_w * density_mult), max_logo_w)
        effective_max_h = min(round(effective_max_h * density_mult), max_logo_h)
        log_debug(LogTags.API, f"Logo density: sparse boost +{(density_mult - 1.0) * 100:.1f}% → target_w={target_logo_w}px  max_h={effective_max_h}px")
    elif is_dense_logo:
        # Dense logos: gentle width reduction (max 10%), aggressive height cap.
        t = (density - 0.60) / (1.0 - 0.60)
        w_mult = 1.0 - (t * 0.10)
        target_logo_w = round(target_logo_w * w_mult)
        effective_max_h = round(canvas_h * (225.0 / 1500) * (1.0 - t * 0.55))
        log_debug(LogTags.API, f"Logo density: dense shrink w×{w_mult:.3f} → target_w={target_logo_w}px  max_h={effective_max_h}px")
    scale = target_logo_w / src_w
    if src_h * scale > effective_max_h:
        scale = effective_max_h / src_h
    if src_w * scale > max_logo_w:
        scale = max_logo_w / src_w

    logo_w = round(src_w * scale)
    logo_h = round(src_h * scale)
    log_debug(LogTags.API, f"Logo result:  {logo_w}x{logo_h}px  scale={scale:.4f}  binding={'height' if src_h * (target_logo_w / src_w) > effective_max_h else 'width'}")

    logo_left = (canvas_w - logo_w) // 2
    logo_top = logo_bottom - logo_h   # bottom-anchored
    return logo_w, logo_h, logo_left, logo_top


def find_bottom_guide_y(psd) -> float | None:
    """The PSD's lowest HORIZONTAL guide in px (locations are stored in 1/32 px), or None.
    In the CL2K/MM2K templates this guide marks where the bottom gradient/fade begins — the
    line fitted posters should reach (1375 / 1415.65625 in the bundled templates)."""
    try:
        gg = psd.image_resources.get_data(1032)
        if not gg:
            return None
        ys = [loc / 32 for loc, direction in gg.data if direction == 1]
        return max(ys) if ys else None
    except Exception:
        return None


def compute_poster_fit_geometry(src_w: int, src_h: int, canvas_w: int, bottom_y: float) -> tuple[int, int, int, int]:
    """Cover-fit a poster into the bordered box (25px sides, top at y=25, bottom at bottom_y —
    the template's lowest horizontal guide, or canvas height − 25 when there is none): scale by
    the LARGER of the width/height ratios so the art always reaches the bottom bound, centered
    horizontally (may overhang the sides), top-aligned. Returns (w, h, left, top) in canvas px.
    The plugin's Fit Poster button mirrors this in JS — keep them in sync."""
    border_px = 25
    box_w = max(1, canvas_w - (border_px * 2))
    box_h = max(1, bottom_y - border_px)
    scale = max(box_w / src_w, box_h / src_h)
    new_w = max(1, round(src_w * scale))
    new_h = max(1, round(src_h * scale))
    pos_left = (canvas_w - new_w) // 2
    pos_top = border_px
    return new_w, new_h, pos_left, pos_top


def _place_poster(pil: Image.Image, canvas_w: int, canvas_h: int, fit_within_border: bool,
                  bottom_y: float | None = None) -> tuple[Image.Image, int, int]:
    """Resize a poster exactly as the PSD export places it. Returns (image, left, top)."""
    if fit_within_border:
        # Cover-fit the bordered box down to the template's bottom guide (or canvas − 25).
        bottom = bottom_y if bottom_y else canvas_h - 25
        new_w, new_h, pos_left, pos_top = compute_poster_fit_geometry(pil.width, pil.height, canvas_w, bottom)
        return pil.resize((new_w, new_h), Image.LANCZOS), pos_left, pos_top
    # Default: cover-fill the full canvas, top-aligned and centered, never cropping (overhang is kept).
    scale = max(canvas_w / pil.width, canvas_h / pil.height)
    new_w, new_h = max(1, round(pil.width * scale)), max(1, round(pil.height * scale))
    return pil.resize((new_w, new_h), Image.LANCZOS), (canvas_w - new_w) // 2, 0


def _place_backdrop(pil: Image.Image, canvas_w: int, canvas_h: int) -> tuple[Image.Image, int]:
    """Fit-to-height (no crop), centred horizontally (may overhang the canvas). Returns (image, left)."""
    scale = canvas_h / pil.height
    new_w = round(pil.width * scale)
    return pil.resize((new_w, canvas_h), Image.LANCZOS), (canvas_w - new_w) // 2


def _place_logo(pil: Image.Image, canvas_w: int, canvas_h: int, as_is: bool = False) -> tuple[Image.Image, int, int, float]:
    """Density-size the logo and convert it to pure white keeping alpha, exactly as the export does.
    A logo taken as is keeps its own colors. Returns (image, left, top, density)."""
    density = _measure_logo_density(pil)
    w, h, left, top = compute_logo_geometry(pil.width, pil.height, canvas_w, canvas_h, density)
    pil = pil.resize((w, h), Image.LANCZOS)
    if as_is:
        return pil, left, top, density
    _, _, _, alpha = pil.split()
    white = Image.new("RGBA", pil.size, (255, 255, 255, 255))
    white.putalpha(alpha)
    return white, left, top, density


def _downgrade_v8_linked_layers(psd) -> int:
    """Rewrite v8 smart-object entries that have no contentID descriptor as v7. Returns the count."""
    from psd_tools.constants import Tag

    downgraded = 0
    tagged = psd._record.layer_and_mask_information.tagged_blocks
    if tagged is None:
        return 0
    for tag in (Tag.LINKED_LAYER1, Tag.LINKED_LAYER2, Tag.LINKED_LAYER3, Tag.LINKED_LAYER_EXTERNAL):
        for entry in tagged.get_data(tag, None) or []:
            if entry.version == 8 and entry.content_descriptor is None:
                entry.version = 7
                downgraded += 1
    return downgraded


def build_psd(
    poster_bytes_list: list[bytes],
    logo_bytes_list: list[bytes],
    backdrop_bytes_list: list[bytes] | None = None,
    canvas_w: int = 1000,
    canvas_h: int = 1500,
    fit_within_border: bool = False,
    template_path: Path | None = None,
    title: str = "",
    year: str = "",
    poster_layer_names: list[str] | None = None,
    backdrop_layer_names: list[str] | None = None,
    logo_as_is: list[bool] | None = None,
) -> bytes:
    """
    Build a layered PSD in memory.

    Template mode (when *template_path* is set):
      - Opens the user's existing PSD template file.
      - Injects each poster image as a separate pixel layer at the bottom of the "POSTER" group, the last-picked on top.
      - Injects each backdrop image at the top of the "POSTER" group, above the posters (fit-to-height, no crop).
      - Injects each logo image as a new PixelLayer at the bottom of the group named "LOGO", the last-picked on top.
      - All other groups/layers in the template (borders, gradients, effects) are preserved.

    Scratch mode (fallback when no template):
      - Creates a blank PSD with poster layers at the bottom and LOGO on top.

    Each poster cover-fills the canvas by default (top-aligned, centered, never cropped —
    non-2:3 art overhangs the canvas). When fit_within_border=True, posters are cover-fit
    into the bordered box (25px sides, top y=25) down to the bottom guide instead.
    The logo is bottom-anchored and turned white, unless logo_as_is marks it (aligned to the logos) to keep its own colors.
    Backdrop images are scaled to fit the canvas height (no crop) and centred horizontally.
    """
    try:
        from psd_tools import PSDImage
        from psd_tools.api.layers import PixelLayer
    except ImportError as exc:
        raise PsdToolsMissing("PSD export requires psd-tools, which is not installed.") from exc

    # ── Open template or create blank canvas ─────────────────────────────────
    if template_path is not None:
        psd = PSDImage.open(str(template_path))
        canvas_w, canvas_h = psd.width, psd.height
        fixed = _downgrade_v8_linked_layers(psd)
        if fixed:
            log_info(LogTags.API, f"Downgraded {fixed} v8 smart-object entr{'y' if fixed == 1 else 'ies'} to v7 for Photoshop compatibility")
    else:
        psd = PSDImage.new("RGB", (canvas_w, canvas_h))
    bottom_guide_y = find_bottom_guide_y(psd)   # None on scratch/guideless PSDs → canvas − 25

    # Build the base display name used for all layer names
    base_name = f"{title} ({year})" if title and year else title or "Poster"

    # ── POSTER(S) ─────────────────────────────────────────────────────────────
    # Inserted in reverse, each at the bottom of the group (index 0), so the first-picked is lowest and the last-picked on top
    _names = poster_layer_names or []
    for idx, poster_bytes in enumerate(reversed(poster_bytes_list)):
        # A per-poster tag (poster_layer_names[i], aligned to the original order) names the layer for the
        # plugin's batch convention; untagged posters fall back to the title-based name.
        orig_idx = len(poster_bytes_list) - 1 - idx
        tag = _names[orig_idx].strip() if orig_idx < len(_names) else ""
        layer_name = tag if tag else (base_name if len(poster_bytes_list) == 1 else f"{base_name} {len(poster_bytes_list) - idx}")
        poster_pil, pos_left, pos_top = _place_poster(
            Image.open(BytesIO(poster_bytes)).convert("RGB"), canvas_w, canvas_h, fit_within_border, bottom_guide_y)

        poster_layer = PixelLayer.frompil(poster_pil, psd, name=layer_name, top=pos_top, left=pos_left)
        # frompil bypasses psd-tools' macroman guard for the legacy name field, so a non-macroman
        # title (★, em dash, CJK) crashes on save; the .name setter routes through the guard,
        # keeping the real title as the Unicode layer name that Photoshop/Photopea display.
        poster_layer.name = layer_name

        if template_path is not None:
            poster_group = psd.find("POSTER")
            if poster_group is not None:
                poster_group.insert(0, poster_layer)
            else:
                log_warning(LogTags.API, "POSTER group not found in template; inserting at root")
                psd.insert(0, poster_layer)
        else:
            psd.insert(0, poster_layer)   # frompil already added the layer; this moves it to the bottom

    if poster_bytes_list:
        log_info(LogTags.API, f"Injected {len(poster_bytes_list)} poster(s) into PSD")

    # ── BACKDROP(S) ───────────────────────────────────────────────────────────
    # Fit to canvas height (no crop), centred horizontally.
    # Placed above all poster layers, at the top of the POSTER group (or of the document); the first-picked ends up on top.
    _bd_names = backdrop_layer_names or []
    for idx, backdrop_bytes in enumerate(reversed(backdrop_bytes_list or [])):
        bd_count = len(backdrop_bytes_list or [])
        # A tagged backdrop keeps the backdrop fit (this block) but gets a convention name for the batch.
        orig_idx = bd_count - 1 - idx
        tag = _bd_names[orig_idx].strip() if orig_idx < len(_bd_names) else ""
        layer_name = tag if tag else (f"{base_name} - Backdrop" if bd_count == 1 else f"{base_name} - Backdrop {bd_count - idx}")
        bg_pil, left = _place_backdrop(Image.open(BytesIO(backdrop_bytes)).convert("RGB"), canvas_w, canvas_h)

        bg_layer = PixelLayer.frompil(bg_pil, psd, name=layer_name, top=0, left=left)
        bg_layer.name = layer_name  # macroman guard for non-latin titles (see poster note)

        if template_path is not None:
            poster_group = psd.find("POSTER")
            if poster_group is not None:
                poster_group.append(bg_layer)   # append = top of the group, above the posters
            else:
                log_warning(LogTags.API, "POSTER group not found in template; appending backdrop at root")
                psd.append(bg_layer)
        else:
            psd.append(bg_layer)

    if backdrop_bytes_list:
        log_info(LogTags.API, f"Injected {len(backdrop_bytes_list)} backdrop(s) into PSD (fit-to-height, no crop)")

    # ── LOGO(S) ───────────────────────────────────────────────────────────────
    # Inserted in reverse, each at the bottom of the LOGO group, so the last-picked ends up on top.
    # Without a LOGO group they go to the top of the document, the first-picked on top.
    valid_logo_count = 0
    _as_is = logo_as_is or []
    for logo_idx, logo_bytes in enumerate(reversed(logo_bytes_list)):
        if not logo_bytes:
            continue
        try:
            logo_pil = Image.open(BytesIO(logo_bytes)).convert("RGBA")
        except Exception as img_exc:
            log_warning(LogTags.API, f"Skipping unreadable logo image #{logo_idx + 1}: {img_exc}")
            continue

        # Density-size + whiten with the shared formula (_place_logo). The Photopea plugin's
        # Place Logo button mirrors this formula client-side (it can't reach this http API
        # from inside HTTPS Photopea) — keep the two in sync.
        src_w, src_h = logo_pil.width, logo_pil.height
        orig_idx = len(logo_bytes_list) - 1 - logo_idx
        as_is = orig_idx < len(_as_is) and _as_is[orig_idx]
        logo_pil, logo_left, logo_top, logo_density = _place_logo(logo_pil, canvas_w, canvas_h, as_is)
        density_label = "sparse" if logo_density < 0.30 else ("dense" if logo_density > 0.60 else "normal")
        log_debug(LogTags.API, f"Logo source: {src_w}x{src_h}px  density={logo_density:.3f} ({density_label})")

        logo_count = len(logo_bytes_list)
        layer_name = f"{base_name} - Logo" if logo_count == 1 else f"{base_name} - Logo {logo_count - logo_idx}"
        parent = psd
        insert_front = False
        if template_path is not None:
            logo_group = psd.find("LOGO")
            if logo_group is not None:
                parent, insert_front = logo_group, True
            else:
                log_warning(LogTags.API, "LOGO group not found in template; inserting at root")

        logo_layer = PixelLayer.frompil(logo_pil, parent, name=layer_name, top=logo_top, left=logo_left)
        logo_layer.name = layer_name  # macroman guard for non-latin titles (see poster note)
        if insert_front:
            # frompil appends at the top; logos go to the bottom of the group
            parent.remove(logo_layer)
            parent.insert(0, logo_layer)

        valid_logo_count += 1

    if valid_logo_count:
        log_info(LogTags.API, f"Injected {valid_logo_count} logo(s) into PSD")

    return _as_file(psd)


def _can_draw(psd) -> bool:
    """Whether psd-tools can render this document here, told from one pixel of it: a layer can need a library this app does not ship."""
    from psd_tools.composite import composite

    try:
        composite(psd, viewport=(0, 0, 1, 1))
    except ImportError:
        return False
    return True


def _as_file(psd) -> bytes:
    """The document as a PSD file. A save redraws the stored preview from every layer; a document
    that cannot be drawn here is written with the preview it has, which is what that save ends with."""
    buf = BytesIO()
    if _can_draw(psd):
        psd.save(buf)
    else:
        psd._record.write(buf)
    return buf.getvalue()
