"""The maker tools' exports: a PSD built from the picked images, the files the editor panels save to the export folders,
and the finished exports the request upload picker lists."""
import re
import traceback
from io import BytesIO
from pathlib import Path
from typing import Literal
from urllib.parse import quote

import requests
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from PIL import Image
from pydantic import BaseModel
from sqlalchemy.orm import Session

from api.maker_shared import _content_disposition, _tmdb_raise_http
from core.auth import mint_psd_access_token, verify_psd_access_token
from core.config import settings as app_settings
from core.logging import LogTags, log_error, log_info, log_user_action, log_warning
from core.process_memory import hand_back_memory
from database import get_db
from models.setting import get_setting_value
from services import apple_tv
from services import fanart
from services import maker_psd
from services import tmdb
from services import tvdb
from services import gemini_kept
from services.maker_export_picker import (SETTING_POSTER_EXPORT_FOLDER, SETTING_PSD_IMAGE_EXPORT_FOLDER, SETTING_PSD_IMAGE_EXPORT_FOLDER_MM2K,
                                          _EXPORT_PICKER_EXTS, _EXPORT_PICKER_SOURCES, _export_picker_roots, list_request_exports)
from util.api_models import FILE_BODY
from util.data.extract import TMDB_TAG_RE
from util.image_types import IMAGE_EXTENSIONS
from util.id_providers import ID_PROVIDER_PATTERN
from util.media_types import TMDB_TYPES

router = APIRouter(prefix="/api/maker-tools", tags=["maker-tools"])

PSD_ID_TAG_REGEX = re.compile(r"\s*\{(?:" + ID_PROVIDER_PATTERN + r")-[^}]+\}", re.IGNORECASE)


# ── PSD Export ───────────────────────────────────────────────────────────────
# The three folders the request picker lists are named in services/maker_export_picker.py.

SETTING_PSD_EXPORT_FOLDER = "psd_export_folder"                   # CL2K export folder
SETTING_PSD_TEMPLATE_PATH = "psd_template_path"                   # CL2K template
SETTING_PSD_OPEN_PHOTOPEA = "psd_open_photopea"
SETTING_PSD_POSTER_FIT_BORDER = "psd_poster_fit_border"
SETTING_LOGO_EXPORT_FOLDER = "logo_export_folder"                 # panel Logo button PNGs (CL2K-only feature, one folder)
# Gallery save buttons (artwork-drive names) — logo is a separate folder from the panel's above.
SETTING_ARTWORK_LOGO_EXPORT_FOLDER = "artwork_logo_export_folder"
SETTING_BACKGROUND_EXPORT_FOLDER = "background_export_folder"
SETTING_SQUAREART_EXPORT_FOLDER = "squareart_export_folder"
# subtype → the folder setting its gallery save button writes into
_ARTWORK_EXPORT_FOLDER_KEYS = {
    "logo": SETTING_ARTWORK_LOGO_EXPORT_FOLDER,
    "background": SETTING_BACKGROUND_EXPORT_FOLDER,
    "squareart": SETTING_SQUAREART_EXPORT_FOLDER,
}
# MM2K counterparts — the CL2K keys above stay the default; these apply when the request is MM2K.
SETTING_PSD_EXPORT_FOLDER_MM2K = "psd_export_folder_mm2k"
SETTING_PSD_TEMPLATE_PATH_MM2K = "psd_template_path_mm2k"

# Bundled default templates — live under backend/assets/. CL2K is the fallback default.
_DEFAULT_TEMPLATE_PATH = Path(__file__).parent.parent / "assets" / "default_template.psd"
_DEFAULT_TEMPLATE_PATH_MM2K = Path(__file__).parent.parent / "assets" / "default_template_mm2k.psd"


def _normalize_psd_style(style: str) -> str:
    """Canonical export style: 'MM2K' when the tag names MM2K, else 'CL2K' (the default).

    Accepts the community tag forms too ("MM2K Style" / "CL2K Style").
    """
    return "MM2K" if "MM2K" in str(style or "").upper() else "CL2K"


def _psd_export_folder_key(style: str) -> str:
    return SETTING_PSD_EXPORT_FOLDER_MM2K if _normalize_psd_style(style) == "MM2K" else SETTING_PSD_EXPORT_FOLDER


def _psd_image_folder_key(style: str) -> str:
    return SETTING_PSD_IMAGE_EXPORT_FOLDER_MM2K if _normalize_psd_style(style) == "MM2K" else SETTING_PSD_IMAGE_EXPORT_FOLDER


def _validate_psd_filename(filename: str) -> None:
    """Reject path traversal and non-PSD names. Raises HTTP 400 on failure.

    Embedded dots are allowed (titles like "Spider-Man... Home" are valid); with
    separators already blocked, a ".." substring can't ascend a directory, so only
    path separators and the bare "."/".." names are rejected.
    """
    if ("/" in filename or "\\" in filename or filename in (".", "..")
            or not filename.lower().endswith(".psd")):
        raise HTTPException(status_code=400, detail="Invalid filename.")


def _psd_storage_dir(db: Session, style: str = "CL2K") -> Path:
    """Directory where saved PSDs live for the given style: the style's configured
    export folder, else the shared temp ``psd_cache`` under the config dir."""
    export_folder = get_setting_value(db, _psd_export_folder_key(style))
    return Path(export_folder) if export_folder else app_settings.config_dir / "psd_cache"


_IMAGE_EXTS = (*IMAGE_EXTENSIONS, ".gif", ".svg")


def _validate_image_filename(filename: str) -> None:
    """Reject path traversal and non-image names. Raises HTTP 400 on failure.

    Embedded dots are allowed; with separators already blocked, a ".." substring
    can't ascend a directory, so only separators and bare "."/".." are rejected.
    """
    if ("/" in filename or "\\" in filename or filename in (".", "..")
            or not filename.lower().endswith(_IMAGE_EXTS)):
        raise HTTPException(status_code=400, detail="Invalid filename.")


def _find_psd_by_title(save_dir: Path, base_stem: str, tmdb_id: str = "") -> Path | None:
    """Return an existing PSD in *save_dir* that represents the SAME item as a New Export of
    "Title (Year)" — the overwrite guard.

    TMDB id is authoritative: a file tagged with a *different* ``{tmdb-…}`` id is a different
    show that merely shares the title/year, so it's NOT a conflict (the two coexist). A match
    is only reported for:
      • a file carrying the same ``{tmdb-<id>}`` tag,
      • a plain untagged "Title (Year)" file (the same item, not yet ID-tagged), or
      • any same-title file when the caller gave no id (can't disambiguate).

    Prefers the exact untagged name, else the most recently modified match.
    """
    requested_id = str(tmdb_id or "").strip()
    target_stem = PSD_ID_TAG_REGEX.sub("", base_stem).strip().lower()
    matches: list[Path] = []
    try:
        for entry in save_dir.iterdir():
            if not (entry.is_file() and entry.suffix.lower() == ".psd"):
                continue
            if PSD_ID_TAG_REGEX.sub("", entry.stem).strip().lower() != target_stem:
                continue
            # Skip files tagged with a different TMDB id — a distinct show, not a conflict.
            if requested_id and (m := TMDB_TAG_RE.search(entry.name)) and m.group(1) != requested_id:
                continue
            matches.append(entry)
    except OSError:
        return None
    if not matches:
        return None
    exact = save_dir / f"{base_stem}.psd"
    return exact if exact in matches else max(matches, key=lambda p: p.stat().st_mtime)


class PsdExportRequest(BaseModel):
    title: str
    year: str = ""
    tmdb_id: str = ""                # TMDB id of the item — used to disambiguate existing PSDs that
                                     # share a title/year but carry different {tmdb-…} tags, and to
                                     # tag newly created PSDs the same way IDarr would
    tvdb_id: str = ""                # only tagged for shows (media_type == "tv"), matching IDarr
    imdb_id: str = ""                # only tagged when it starts with "tt", matching IDarr
    media_type: str = ""             # "movie" | "tv" | "collection"
    style: str = ""                  # "CL2K" | "MM2K" (from the request's style tag) — picks the
                                     # template + export/image folder; blank/unknown defaults to CL2K
    poster_paths: list[str] = []     # TMDB file_paths e.g. ["/abc.jpg"] — each becomes a separate pixel layer
    backdrop_paths: list[str] = []   # TMDB backdrop file_paths — fit-to-height, no crop, placed above the posters
    logo_paths: list[str] = []       # TMDB file_paths — each becomes a separate logo layer
    logo_as_is: list[bool] = []      # Aligned to logo_paths — True keeps that logo's own colors instead of turning it white
    use_existing: bool = False       # When True: open existing PSD in export folder and inject layers into it
    confirm_overwrite: bool = False  # When True: proceed with a New Export even if a PSD for this title exists
    poster_layer_names: list[str] = []  # Per-poster layer names aligned to poster_paths — a tagged poster
                                     # (e.g. "s1"/"s0"/"main"/"show"/"c"/"cls"/"s2015") is named so the
                                     # plugin's batch recognizes it as a variant; "" leaves the default
                                     # title-based name
    backdrop_layer_names: list[str] = []  # Same, aligned to backdrop_paths — a tagged backdrop keeps the
                                     # backdrop fit (scaled to height, no crop) but gets a variant name


def _is_export_ref_valid(ref: str) -> bool:
    """Export refs are source-qualified: a TMDB file_path ('/abc.jpg'), an absolute TVDB /
    fanart.tv / Apple TV artwork URL, or a kept Gemini result ('gemini:<item>/<file>')."""
    if ref.startswith("/"):
        return ".." not in ref
    if gemini_kept.is_ref(ref):
        return gemini_kept.is_valid_ref(ref)
    return tvdb.is_tvdb_image_url(ref) or fanart.is_fanart_image_url(ref) or apple_tv.is_apple_image_url(ref)


def _fetch_tmdb_image_bytes(path: str, api_key: str) -> bytes:
    """Download a full-resolution image for the PSD export and return raw bytes.

    Accepts any source's ref: a TMDB file_path is expanded against the TMDB CDN, while TVDB and
    fanart.tv refs are already absolute artwork URLs.

    If the original is an SVG (common for TMDB logos), converts it to a
    high-quality PNG in-process using cairosvg at 2000px wide.
    """
    if gemini_kept.is_ref(path):
        return gemini_kept.read_ref(path)
    url = tmdb.image_url(path) if path.startswith("/") else path
    # api_key is not needed for image CDN but included for consistency / future auth
    resp = requests.get(url, timeout=30)
    if resp.status_code != 200:
        raise _tmdb_raise_http("image download", status=resp.status_code)

    content = resp.content
    # Detect SVG: TMDB logo originals are often SVG files which Pillow cannot open.
    # Convert to high-quality PNG using cairosvg (Cairo vector renderer) so the
    # logo retains full vector fidelity at whatever size the PSD canvas requires.
    content_type = resp.headers.get("content-type", "").lower()
    is_svg = "svg" in content_type or content.lstrip()[:5].lower().startswith(b"<svg") or content.lstrip()[:38].lower().startswith(b"<?xml")
    if is_svg:
        log_info(LogTags.API, f"SVG logo detected — rendering to PNG via cairosvg at 2000px: {path}")
        try:
            import cairosvg
            # Render at 2000px wide; the logo sizing logic will scale it down appropriately.
            content = cairosvg.svg2png(bytestring=content, output_width=2000)
        except ImportError:
            log_warning(LogTags.API, "cairosvg is not installed — SVG logo cannot be converted; skipping logo")
            return b""
        except Exception as svg_exc:
            log_warning(LogTags.API, f"SVG conversion failed: {svg_exc}; skipping logo")
            return b""

    return content


def _build_idarr_id_suffix(payload: "PsdExportRequest") -> str:
    """Build the ID-tag suffix (e.g. ``" {tmdb-27205} {imdb-tt1375666}"``) exactly as IDarr
    would for this item: tmdb → tvdb (shows only) → imdb (must start with ``tt``)."""
    parts: list[str] = []
    tmdb_id = str(payload.tmdb_id or "").strip()
    if tmdb_id:
        parts.append(f"tmdb-{tmdb_id}")
    tvdb_id = str(payload.tvdb_id or "").strip()
    if tvdb_id and str(payload.media_type or "").strip().lower() == "tv":
        parts.append(f"tvdb-{tvdb_id}")
    imdb_id = str(payload.imdb_id or "").strip()
    if imdb_id.startswith("tt"):
        parts.append(f"imdb-{imdb_id}")
    return "".join(f" {{{part}}}" for part in parts)


class _PsdMatchAmbiguous(Exception):
    """Raised when several PSDs share the title/year stem but none can be tied to the
    requested TMDB id, so reusing one would risk injecting layers into the wrong file."""


def _find_existing_psd(save_dir: Path, base_stem: str, tmdb_id: str = "") -> Path | None:
    """Find an existing ``.psd`` in *save_dir* for the title/year *base_stem*
    (e.g. ``"Inception (2010)"``), tolerant of IDarr ID tags appended to the name.

    Resolution order (TMDB id is the collision-safe key, mirroring poster matching):
      1. A file carrying the matching ``{tmdb-<id>}`` tag — unambiguous.
      2. The plain untagged ``"<base_stem>.psd"`` — not yet renamed by IDarr.
      3. The single remaining stem-match (tags stripped) when there's exactly one.

    Returns ``None`` when nothing matches. Raises ``_PsdMatchAmbiguous`` when multiple
    stem-matches exist but none can be tied to *tmdb_id* (so we don't guess wrong).
    """
    target = base_stem.strip().lower()
    requested_id = str(tmdb_id or "").strip()

    stem_matches: list[Path] = []
    try:
        for entry in save_dir.iterdir():
            if not entry.is_file() or entry.suffix.lower() != ".psd":
                continue
            if PSD_ID_TAG_REGEX.sub("", entry.stem).strip().lower() == target:
                stem_matches.append(entry)
    except OSError:
        return None

    if not stem_matches:
        return None

    # 1. Prefer the file whose {tmdb-<id>} tag matches the requested item.
    if requested_id:
        id_matches = [
            p for p in stem_matches
            if (m := TMDB_TAG_RE.search(p.name)) and m.group(1) == requested_id
        ]
        if id_matches:
            return max(id_matches, key=lambda p: p.stat().st_mtime)

    # 2. Fall back to a plain, untagged title/year file (not yet ID-tagged by IDarr).
    untagged = [p for p in stem_matches if not TMDB_TAG_RE.search(p.name)]
    if untagged:
        exact = save_dir / f"{base_stem}.psd"
        if exact in untagged:
            return exact
        return max(untagged, key=lambda p: p.stat().st_mtime)

    # 3. Any remaining files carry a DIFFERENT {tmdb-…} tag (id-matches and untagged are
    #    already handled above). When the caller gave an id, reusing one would inject layers
    #    into another show that happens to share the same "Title (Year)" — don't guess. Only a
    #    lone stem-match with no requested id is safe to reuse.
    if not requested_id and len(stem_matches) == 1:
        return stem_matches[0]
    raise _PsdMatchAmbiguous()


@router.post("/tmdb/psd-export")
def tmdb_psd_export(payload: PsdExportRequest, db: Session = Depends(get_db)):
    """Download selected TMDB images and return a layered PSD file.

    Optionally also saves the PSD to the configured export folder.
    """
    try:
        return _tmdb_psd_export_impl(payload, db)
    except HTTPException:
        raise
    except Exception as exc:
        log_error(LogTags.API, f"Unhandled PSD export error: {exc}\n{traceback.format_exc()}")
        raise HTTPException(status_code=500, detail=f"PSD export failed: {exc}")
    finally:
        hand_back_memory()


def _fetch_export_images(payload: PsdExportRequest, api_key: str) -> tuple[list[bytes], list[bytes], list[bytes], list[bool]]:
    """Download the selected poster/backdrop/logo images from whichever source each ref names.

    Returns (posters, backdrops, logos, logo_as_is); logo entries that fail SVG conversion are dropped, with their as-is mark.
    """
    try:
        poster_bytes_list = [_fetch_tmdb_image_bytes(p, api_key) for p in payload.poster_paths]
        backdrop_bytes_list = [_fetch_tmdb_image_bytes(p, api_key) for p in payload.backdrop_paths]
        as_is = payload.logo_as_is + [False] * len(payload.logo_paths)
        logos = [(b, keep) for p, keep in zip(payload.logo_paths, as_is) if (b := _fetch_tmdb_image_bytes(p, api_key))]
    except HTTPException:
        raise
    except Exception as exc:
        log_error(LogTags.API, f"PSD export image fetch failed: {exc}\n{traceback.format_exc()}")
        raise HTTPException(status_code=502, detail=f"Failed to download image: {exc}")
    return poster_bytes_list, backdrop_bytes_list, [b for b, _ in logos], [keep for _, keep in logos]


def _resolve_new_export_template(db: Session, style: str = "CL2K") -> Path | None:
    """Template for a New Export of the given style: user-configured PSD → bundled
    default for that style → None (scratch)."""
    is_mm2k = _normalize_psd_style(style) == "MM2K"
    template_key = SETTING_PSD_TEMPLATE_PATH_MM2K if is_mm2k else SETTING_PSD_TEMPLATE_PATH
    default_path = _DEFAULT_TEMPLATE_PATH_MM2K if is_mm2k else _DEFAULT_TEMPLATE_PATH
    template_setting = get_setting_value(db, template_key)
    if template_setting:
        candidate = Path(template_setting)
        if candidate.is_file():
            return candidate
        log_warning(LogTags.API, f"PSD template not found at configured path: {template_setting}; falling back to default")
    if default_path.is_file():
        log_info(LogTags.API, f"Using bundled default PSD template ({'MM2K' if is_mm2k else 'CL2K'})")
        return default_path
    return None


def _tmdb_psd_export_impl(payload: PsdExportRequest, db: Session) -> Response:
    # ── Validate image paths (a blank selection is allowed — it yields the
    #    template/existing PSD as-is; refs are a TMDB file_path or an absolute TVDB URL) ──
    all_paths = list(payload.poster_paths) + list(payload.backdrop_paths) + list(payload.logo_paths)
    for p in all_paths:
        if not _is_export_ref_valid(p):
            raise HTTPException(status_code=400, detail="Invalid image path.")

    # ── Resolve names + save destination ──
    #   - export_folder set     → save there
    #   - else open_photopea on → save to /config/psd_cache (temp, URL-accessible)
    #   - else                  → stream bytes as a browser download (no saving)
    safe_title = re.sub(r'[<>:"/\\|?*]', "", payload.title).strip()
    # Strip leading dots so the file isn't hidden — scanner/renamer/idarr skip dotfiles
    safe_title = safe_title.lstrip(".").strip()
    base_stem = f"{safe_title} ({payload.year})" if payload.year else safe_title
    filename = f"{base_stem}.psd"
    output_filename = f"{base_stem}{_build_idarr_id_suffix(payload)}.psd"

    # Style (CL2K/MM2K) selects the template + export/image folders; blank/unknown → CL2K.
    style = _normalize_psd_style(payload.style)
    export_folder = get_setting_value(db, _psd_export_folder_key(style))
    open_photopea = (get_setting_value(db, SETTING_PSD_OPEN_PHOTOPEA) or "").lower() == "true"
    save_dir: Path | None = _psd_storage_dir(db, style) if (export_folder or open_photopea) else None

    # ── Resolve template + handle conflicts BEFORE fetching any images ──
    #   use_existing=True  → reuse the existing PSD (404 not-found if none)
    #   use_existing=False → guard against silently overwriting an existing title (409 exists),
    #                        then configured template → bundled default → scratch
    template_path: Path | None = None
    overwrite_target: Path | None = None   # same-item predecessor to remove after a rename overwrite
    if payload.use_existing:
        if save_dir is None:
            raise HTTPException(
                status_code=400,
                detail="No export folder is configured. Configure a PSD export folder in Settings to use this feature.",
            )
        try:
            existing_psd = _find_existing_psd(save_dir, base_stem, payload.tmdb_id)
        except _PsdMatchAmbiguous:
            # Several PSDs share this title/year but none match the TMDB id — don't guess and
            # risk layering into the wrong file. Surface as not-found so the UI offers "create new".
            log_info(LogTags.API, f"Existing PSD ambiguous for {filename} (tmdb-{payload.tmdb_id or '?'}); not reusing", folder=str(save_dir))
            existing_psd = None
        if existing_psd is None:
            return JSONResponse(status_code=404, content={"not_found": True, "expected_filename": filename})
        template_path = existing_psd
        output_filename = existing_psd.name
        log_info(LogTags.API, f"Existing PSD found: {existing_psd.name}", folder=str(save_dir))
    else:
        if save_dir is not None:
            existing = _find_psd_by_title(save_dir, base_stem, payload.tmdb_id)
            if existing is not None:
                if not payload.confirm_overwrite:
                    return JSONResponse(status_code=409, content={"exists": True, "existing_filename": existing.name})
                # Confirmed overwrite: if the existing file's name differs from the new output
                # (e.g. an untagged "Title (Year)" file we're now ID-tagging), remove it after a
                # successful write so the export replaces it instead of leaving a duplicate.
                if existing.name != output_filename:
                    overwrite_target = existing
        template_path = _resolve_new_export_template(db, style)

    # ── Commit: require the TMDB key only when images need fetching, then fetch them ──
    api_key = tmdb.saved_key(db)
    if all_paths and not api_key:
        raise HTTPException(status_code=400, detail="TMDB API key not configured.")
    poster_bytes_list, backdrop_bytes_list, logo_bytes_list, logo_as_is = _fetch_export_images(payload, api_key)

    # Pass through byte-for-byte.
    passthrough = template_path is not None and not all_paths
    if passthrough:
        try:
            psd_bytes = template_path.read_bytes()
        except OSError as exc:
            log_error(LogTags.API, f"PSD read failed: {exc}")
            raise HTTPException(status_code=500, detail=f"Failed to read PSD: {exc}")
        log_info(LogTags.API, f"No images selected — passing {template_path.name} through untouched")
    else:
        # Optional override to fit posters inside a 25px border while preserving aspect
        # ratio. Canvas/template/backdrop/logo behavior is unchanged.
        fit_within_border = (get_setting_value(db, SETTING_PSD_POSTER_FIT_BORDER) or "").lower() == "true"
        if fit_within_border:
            log_info(LogTags.API, "Poster fit override enabled: fit within 25px border (top-aligned)")

        try:
            psd_bytes = maker_psd.build_psd(
                poster_bytes_list,
                logo_bytes_list,
                backdrop_bytes_list=backdrop_bytes_list,
                fit_within_border=fit_within_border,
                template_path=template_path,
                title=payload.title,
                year=payload.year,
                poster_layer_names=payload.poster_layer_names,
                backdrop_layer_names=payload.backdrop_layer_names,
                logo_as_is=logo_as_is,
            )
        except Exception as exc:
            log_error(LogTags.API, f"PSD build failed: {exc}\n{traceback.format_exc()}")
            raise HTTPException(status_code=500, detail=f"Failed to build PSD: {exc}")

    # ── Persist to the save folder, or stream as a browser download ──
    if save_dir is not None:
        try:
            save_dir.mkdir(parents=True, exist_ok=True)
            destination = save_dir / output_filename
            if passthrough and destination == template_path:
                # untouched use_existing re-export: already in place
                log_info(LogTags.API, f"PSD already in place: {output_filename}", folder=str(save_dir))
            else:
                destination.write_bytes(psd_bytes)
                log_info(LogTags.API, f"PSD saved: {output_filename}", folder=str(save_dir))
        except Exception as exc:
            log_warning(LogTags.API, f"PSD save failed: {exc}")
            raise HTTPException(status_code=500, detail=f"Failed to save PSD: {exc}")
        # Remove the superseded predecessor (e.g. the untagged file we just re-tagged), now that
        # the new PSD is safely written. Never touches the file we just wrote.
        if overwrite_target is not None and overwrite_target != (save_dir / output_filename):
            try:
                overwrite_target.unlink()
                log_info(LogTags.API, f"Removed superseded PSD: {overwrite_target.name}", folder=str(save_dir))
            except OSError as exc:
                log_warning(LogTags.API, f"Could not remove superseded PSD {overwrite_target.name}: {exc}")
        log_user_action("Exported PSD from TMDB images", title=payload.title, year=payload.year)
        cleared_refs = gemini_kept.clear_used(all_paths)
        # When a password is set, Photopea fetches the PSD via files:[url] and can't send the
        # Bearer header — append a signed, file-scoped, expiring token it can use instead.
        # style rides along so the serve/save/JPG round-trip resolves the same style's folder.
        # quote the filename: an unencoded "&" in a title collides with the query separators below and truncates it
        psd_url = f"/api/maker-tools/psd-exports/{quote(output_filename)}"
        token_pair = mint_psd_access_token(db, output_filename)
        if token_pair is not None:
            sig, exp = token_pair
            psd_url = f"{psd_url}?token={sig}&exp={exp}&style={style}"
        else:
            psd_url = f"{psd_url}?style={style}"
        return JSONResponse({
            "filename": output_filename,
            "psd_url": psd_url,
            "open_photopea": open_photopea,
            "style": style,
            "cleared_refs": cleared_refs,
        })

    log_user_action("Exported PSD from TMDB images", title=payload.title, year=payload.year)
    cleared_refs = gemini_kept.clear_used(all_paths)
    return Response(
        content=psd_bytes,
        media_type="application/octet-stream",
        headers={"Content-Disposition": _content_disposition("attachment", output_filename),
                 # the download body is the PSD itself, so the cleared refs ride in a header
                 "X-Gemini-Cleared": ",".join(quote(r, safe="") for r in cleared_refs)},
    )


@router.get("/psd-exports/{filename}")
def serve_psd_export(filename: str, token: str = "", exp: str = "", style: str = "", db: Session = Depends(get_db)) -> Response:
    """Serve a previously-saved PSD file from the style's configured export folder.

    Used by the Photopea integration to load the file directly from the server. This route is
    exempt from the password middleware (Photopea can't send the Bearer header); instead, when
    a password is set it requires a signed, file-scoped ?token=&exp= minted at export time.
    ``style`` (CL2K/MM2K) picks the folder the PSD was saved to; blank/unknown defaults to CL2K.
    Security: filename is validated (no slashes, no traversal, must end in .psd).
    """
    _validate_psd_filename(filename)
    if not verify_psd_access_token(db, filename, token, exp):
        raise HTTPException(status_code=401, detail="Unauthorized")
    file_path = _psd_storage_dir(db, style) / filename
    if not file_path.is_file():
        raise HTTPException(status_code=404, detail="File not found.")

    return Response(
        content=file_path.read_bytes(),
        media_type="application/octet-stream",
        headers={
            "Content-Disposition": _content_disposition("inline", filename),
            "Access-Control-Allow-Origin": "*",
        },
    )


class ExportSaved(BaseModel):
    """A file an editor panel sent, written to its export folder."""

    filename: str
    saved: Literal[True]
    folder: str  # shown in the panel's "Saved" note


@router.put("/psd-exports/{filename}", openapi_extra=FILE_BODY)
async def upload_psd_to_export_folder(filename: str, request: Request, style: str = "", db: Session = Depends(get_db)) -> ExportSaved:
    """Accept a PSD file upload and save it to the style's configured export folder.

    Used when 'Use Existing PSD' detects no file at the expected path — the user
    can select their local PSD and upload it here so the next export can reuse it —
    and when Photopea saves the edited PSD back. ``style`` (CL2K/MM2K) picks the folder;
    blank/unknown defaults to CL2K.
    Security: filename is validated (no slashes, no traversal, must end in .psd).
    """
    _validate_psd_filename(filename)
    save_dir = _psd_storage_dir(db, style)

    try:
        save_dir.mkdir(parents=True, exist_ok=True)
        body = await request.body()
        if not body:
            raise HTTPException(status_code=400, detail="Empty request body.")
        (save_dir / filename).write_bytes(body)
        log_user_action("Uploaded PSD to export folder", filename=filename, folder=str(save_dir))
    except HTTPException:
        raise
    except Exception as exc:
        log_error(LogTags.API, f"PSD upload failed: {exc}\n{traceback.format_exc()}")
        raise HTTPException(status_code=500, detail=f"Failed to save uploaded PSD: {exc}")

    return ExportSaved(filename=filename, saved=True, folder=str(save_dir))


@router.put("/image-exports/{filename}", openapi_extra=FILE_BODY)
async def save_image_export(filename: str, request: Request, style: str = "", db: Session = Depends(get_db)) -> ExportSaved:
    """Write an exported image (JPG/PNG/…) to the style's configured image export folder.

    Used by the Photopea wrapper's Export-As / JPG button when an image export
    folder is configured (otherwise the wrapper downloads the image in-browser).
    ``style`` (CL2K/MM2K) picks the folder; blank/unknown defaults to CL2K.
    Security: filename is validated (no traversal, must be an image extension).
    """
    _validate_image_filename(filename)
    folder = (get_setting_value(db, _psd_image_folder_key(style)) or "").strip()
    if not folder:
        raise HTTPException(status_code=400, detail="No image export folder configured.")
    save_dir = Path(folder)

    try:
        save_dir.mkdir(parents=True, exist_ok=True)
        body = await request.body()
        if not body:
            raise HTTPException(status_code=400, detail="Empty request body.")
        (save_dir / filename).write_bytes(body)
        log_user_action("Saved exported image", filename=filename, folder=str(save_dir))
    except HTTPException:
        raise
    except Exception as exc:
        log_error(LogTags.API, f"Image export save failed: {exc}\n{traceback.format_exc()}")
        raise HTTPException(status_code=500, detail=f"Failed to save image: {exc}")

    return ExportSaved(filename=filename, saved=True, folder=str(save_dir))


@router.put("/logo-exports/{filename}", openapi_extra=FILE_BODY)
async def save_logo_export(filename: str, request: Request, db: Session = Depends(get_db)) -> ExportSaved:
    """Write a logo PNG (the panel's Logo button — the PSD's LOGO group, trimmed) to the
    configured logo export folder.

    One folder for all styles: logos only exist on CL2K templates (MM2K uses text titles).
    400s when unconfigured so the panel falls back to a browser download.
    Security: filename is validated (no traversal, must be an image extension).
    """
    _validate_image_filename(filename)
    folder = (get_setting_value(db, SETTING_LOGO_EXPORT_FOLDER) or "").strip()
    if not folder:
        raise HTTPException(status_code=400, detail="No logo export folder configured.")
    save_dir = Path(folder)

    try:
        save_dir.mkdir(parents=True, exist_ok=True)
        body = await request.body()
        if not body:
            raise HTTPException(status_code=400, detail="Empty request body.")
        (save_dir / filename).write_bytes(body)
        log_user_action("Saved exported logo", filename=filename, folder=str(save_dir))
    except HTTPException:
        raise
    except Exception as exc:
        log_error(LogTags.API, f"Logo export save failed: {exc}\n{traceback.format_exc()}")
        raise HTTPException(status_code=500, detail=f"Failed to save logo: {exc}")

    return ExportSaved(filename=filename, saved=True, folder=str(save_dir))


@router.put("/squareart-exports/{filename}", openapi_extra=FILE_BODY)
async def save_squareart_export(filename: str, request: Request, db: Session = Depends(get_db)) -> ExportSaved:
    """Write a panel-cropped square-art JPG to the square art export folder (shared with the
    gallery crop tool). Bytes arrive already cropped client-side.
    400s when unconfigured so the panel falls back to a browser download.
    Security: filename is validated (no traversal, must be an image extension).
    """
    _validate_image_filename(filename)
    folder = (get_setting_value(db, SETTING_SQUAREART_EXPORT_FOLDER) or "").strip()
    if not folder:
        raise HTTPException(status_code=400, detail="No square art export folder configured.")
    save_dir = Path(folder)

    try:
        save_dir.mkdir(parents=True, exist_ok=True)
        body = await request.body()
        if not body:
            raise HTTPException(status_code=400, detail="Empty request body.")
        (save_dir / filename).write_bytes(body)
        log_user_action("Saved exported square art", filename=filename, folder=str(save_dir))
    except HTTPException:
        raise
    except Exception as exc:
        log_error(LogTags.API, f"Square art export save failed: {exc}\n{traceback.format_exc()}")
        raise HTTPException(status_code=500, detail=f"Failed to save square art: {exc}")

    return ExportSaved(filename=filename, saved=True, folder=str(save_dir))


@router.put("/background-exports/{filename}", openapi_extra=FILE_BODY)
async def save_background_export(filename: str, request: Request, db: Session = Depends(get_db)) -> ExportSaved:
    """Write a background JPG the Photoshop panel saved from an edit tab (Save BG) to the background
    export folder, the one the gallery's background saves use.
    400s when unconfigured so the panel falls back to its own folder.
    Security: filename is validated (no traversal, must be an image extension).
    """
    _validate_image_filename(filename)
    folder = (get_setting_value(db, SETTING_BACKGROUND_EXPORT_FOLDER) or "").strip()
    if not folder:
        raise HTTPException(status_code=400, detail="No background export folder configured.")
    save_dir = Path(folder)

    try:
        save_dir.mkdir(parents=True, exist_ok=True)
        body = await request.body()
        if not body:
            raise HTTPException(status_code=400, detail="Empty request body.")
        (save_dir / filename).write_bytes(body)
        log_user_action("Saved exported background", filename=filename, folder=str(save_dir))
    except HTTPException:
        raise
    except Exception as exc:
        log_error(LogTags.API, f"Background export save failed: {exc}\n{traceback.format_exc()}")
        raise HTTPException(status_code=500, detail=f"Failed to save background: {exc}")

    return ExportSaved(filename=filename, saved=True, folder=str(save_dir))


@router.put("/poster-exports/{filename}", openapi_extra=FILE_BODY)
async def save_poster_export(filename: str, request: Request, db: Session = Depends(get_db)) -> ExportSaved:
    """Write a poster JPG (the panel's Poster button — the selected poster layer, exported alone
    and named by its tag: plain / - Season N / - Specials) to the poster export folder.
    400s when unconfigured so the panel falls back to a browser download.
    Security: filename is validated (no traversal, must be an image extension).
    """
    _validate_image_filename(filename)
    folder = (get_setting_value(db, SETTING_POSTER_EXPORT_FOLDER) or "").strip()
    if not folder:
        raise HTTPException(status_code=400, detail="No poster export folder configured.")
    save_dir = Path(folder)

    try:
        save_dir.mkdir(parents=True, exist_ok=True)
        body = await request.body()
        if not body:
            raise HTTPException(status_code=400, detail="Empty request body.")
        (save_dir / filename).write_bytes(body)
        log_user_action("Saved exported poster", filename=filename, folder=str(save_dir))
    except HTTPException:
        raise
    except Exception as exc:
        log_error(LogTags.API, f"Poster export save failed: {exc}\n{traceback.format_exc()}")
        raise HTTPException(status_code=500, detail=f"Failed to save poster: {exc}")

    return ExportSaved(filename=filename, saved=True, folder=str(save_dir))


# ---------------------------------------------------------------------------
# Export picker: the Community Requests Upload button lists finished exports already on the
# server (panel Poster / JPG exports) so makers can post without the OS file dialog.
# ---------------------------------------------------------------------------
_EXPORT_THUMB_SIZE = (320, 480)
PosterExportSource = Literal[*(source for source, _key in _EXPORT_PICKER_SOURCES)]


class PosterExportFolder(BaseModel):
    source: PosterExportSource
    folder: str
    exists: bool


class PosterExportFile(BaseModel):
    name: str
    source: PosterExportSource
    size: int
    mtime: float  # unix seconds
    season: int | None  # 0 = Specials, None = a plain poster
    collection: bool
    match: Literal["exact", "item"] | None
    requested: bool
    selected: bool


class PosterExportList(BaseModel):
    folders: list[PosterExportFolder]
    files: list[PosterExportFile]
    truncated: bool
    seasons: list[int]


@router.get("/poster-exports")
def list_poster_exports(tmdb_id: int | None = None, tvdb_id: int | None = None, title: str = "",
                        year: int | None = None, media_type: str = "", season_number: int | None = None,
                        notes: str = "", db: Session = Depends(get_db)) -> PosterExportList:
    """The request upload picker's file list (list_request_exports). The request is described by its
    ids, title, year, type (movie/show/season/collection/person), season number and notes. Sync on purpose."""
    return PosterExportList(**list_request_exports(db, tmdb_id=tmdb_id, tvdb_id=tvdb_id, title=title, year=year,
                                                   media_type=media_type, season_number=season_number, notes=notes))


def _resolve_export_file(db: Session, source: str, filename: str) -> Path:
    """`filename` inside the export folder `source` names, or 4xx. Containment is the security
    boundary: GET is auth-exempt so <img src> thumbnails work."""
    _validate_image_filename(filename)
    if not filename.lower().endswith(_EXPORT_PICKER_EXTS):
        raise HTTPException(status_code=400, detail="Invalid filename.")
    root = dict(_export_picker_roots(db)).get(str(source or "poster").strip().lower())
    if root is None:
        raise HTTPException(status_code=400, detail="Unknown or unconfigured export folder.")
    root = root.resolve()
    target = (root / filename).resolve()
    if target.parent != root:
        raise HTTPException(status_code=403, detail="Path is outside the export folder.")
    if not target.is_file():
        raise HTTPException(status_code=404, detail="File not found.")
    return target


@router.get("/poster-exports/{filename}")
def serve_poster_export(filename: str, source: str = "poster", thumb: bool = False,
                        db: Session = Depends(get_db)) -> Response:
    """One export for the request picker: a small JPEG preview with ?thumb=1, else the file
    itself (the browser re-wraps it as an upload)."""
    target = _resolve_export_file(db, source, filename)
    if not thumb:
        return FileResponse(str(target), headers={"Cache-Control": "no-cache"})
    try:
        with Image.open(target) as im:
            im.draft("RGB", _EXPORT_THUMB_SIZE)
            im.thumbnail(_EXPORT_THUMB_SIZE)
            buf = BytesIO()
            im.convert("RGB").save(buf, format="JPEG", quality=82)
    except Exception as exc:
        raise HTTPException(status_code=415, detail=f"Could not read image: {exc}")
    return Response(buf.getvalue(), media_type="image/jpeg", headers={"Cache-Control": "no-cache"})


class SaveGalleryArtworkRequest(BaseModel):
    path: str                        # TMDB file_path ('/abc.png') or absolute TVDB / fanart.tv artwork URL
    subtype: str = "logo"            # logo | background | squareart — picks the export folder + name tag
    title: str
    media_type: str = "movie"        # movie | tv | collection
    year: int | None = None
    tmdb_id: int | None = None
    tvdb_id: int | None = None
    imdb_id: str | None = None
    confirm_overwrite: bool = False
    # squareart only: crop rect in the SOURCE image's own pixels (square side crop_size)
    crop_x: int | None = None
    crop_y: int | None = None
    crop_size: int | None = None


class GalleryArtworkSaved(BaseModel):
    status: Literal["added", "exists"]  # exists = the file is already there, and nothing was saved
    written: str


class ArtworkExportExists(BaseModel):
    exists: bool


@router.post("/artwork-exports")
def save_gallery_artwork(request: SaveGalleryArtworkRequest, db: Session = Depends(get_db)) -> GalleryArtworkSaved:
    """Fetch a gallery image (TMDB/TheTVDB/fanart.tv) server-side and save it into the subtype's configured
    export folder under IDarr's canonical artwork name (`Title (Year) {ids} - logo.png` /
    ` - background.jpg` / ` - squareart.jpg`), so the file is ready to drop onto an artwork
    drive. Square art takes a crop rect to cut a square out of a poster.

    Returns status "exists" (without downloading) when a same-named file is already in the
    folder and confirm_overwrite is False, mirroring the Artwork Finder's add flow.
    """
    from services import artwork_finder as af

    folder_key = _ARTWORK_EXPORT_FOLDER_KEYS.get(request.subtype)
    if folder_key is None:
        raise HTTPException(status_code=400, detail="subtype must be logo, background, or squareart")
    if not _is_export_ref_valid(request.path):
        raise HTTPException(status_code=400, detail="Invalid image path")
    if apple_tv.is_apple_image_url(request.path) and request.crop_size is None:
        problem = apple_tv.role_fit_problem(request.subtype, request.path)
        if problem:
            raise HTTPException(status_code=400, detail=problem)
    folder = (get_setting_value(db, folder_key) or "").strip()
    if not folder:
        raise HTTPException(status_code=400, detail=f"No {request.subtype} export folder configured.")
    media_type = (request.media_type or "").strip().lower()
    if media_type not in TMDB_TYPES:
        raise HTTPException(status_code=400, detail="media_type must be movie, tv, or collection")
    crop = None
    if request.crop_size is not None:
        if request.subtype != "squareart":
            raise HTTPException(status_code=400, detail="crop only applies to squareart")
        if request.crop_size <= 0:
            raise HTTPException(status_code=400, detail="crop size must be positive")
        crop = (request.crop_x or 0, request.crop_y or 0, request.crop_size, request.crop_size)

    item = af.FinderItem(title=request.title.strip(), year=request.year, tmdb_id=request.tmdb_id,
                         tvdb_id=request.tvdb_id, imdb_id=(request.imdb_id or None), media_type=media_type)
    filename = af.build_filename(item, request.subtype)
    dest = Path(folder) / filename
    if dest.exists() and not request.confirm_overwrite:
        return GalleryArtworkSaved(status="exists", written=filename)

    try:
        content = _fetch_tmdb_image_bytes(request.path, "")
    except HTTPException:
        raise
    except Exception as exc:
        raise _tmdb_raise_http("image download", exc=exc)
    if not content:
        raise HTTPException(status_code=502, detail="Failed to fetch or convert the image.")
    try:
        # Crop / encode per subtype (logo → PNG, background/squareart → JPEG), via the
        # Artwork Finder's own pipeline so the bytes match a scope add exactly.
        content = af.prepare_artwork_payload(content, request.subtype, crop=crop)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(content)
    except Exception as exc:
        log_error(LogTags.API, f"Gallery artwork save failed: {exc}\n{traceback.format_exc()}")
        raise HTTPException(status_code=500, detail=f"Failed to save {request.subtype}: {exc}")

    log_user_action("Saved gallery artwork to export folder", subtype=request.subtype,
                    filename=filename, folder=folder)
    return GalleryArtworkSaved(status="added", written=filename)


@router.get("/artwork-exports/{subtype}/{filename}")
def artwork_export_exists(subtype: str, filename: str, db: Session = Depends(get_db)) -> ArtworkExportExists:
    """Whether this file is already in the subtype's export folder (a gallery save, or the panel's
    Save BG). The editor panels' backdrop step asks this instead of looking at the maker's network
    share, where a new file can stay unseen for half a minute."""
    folder_key = _ARTWORK_EXPORT_FOLDER_KEYS.get(subtype)
    if folder_key is None:
        raise HTTPException(status_code=400, detail="subtype must be logo, background, or squareart")
    _validate_image_filename(filename)
    folder = (get_setting_value(db, folder_key) or "").strip()
    if not folder:
        raise HTTPException(status_code=400, detail=f"No {subtype} export folder configured.")
    return ArtworkExportExists(exists=(Path(folder) / filename).is_file())
