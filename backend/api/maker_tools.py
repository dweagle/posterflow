import base64
import os
import threading
import time
import traceback
import zipfile
from io import BytesIO
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Response
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session

from api.maker_export import _fetch_tmdb_image_bytes, _is_export_ref_valid, _normalize_psd_style, _validate_psd_filename
from api.maker_shared import _content_disposition, _tmdb_raise_http
from core.auth import mint_psd_access_token
from core.logging import LogTags, log_error, log_user_action, log_warning
from database import get_db
from services import gemini_kept
from util.image_sources import BROWSE_SOURCES
from util.media_types import TMDB_TYPES

router = APIRouter(prefix="/api/maker-tools", tags=["maker-tools"])


class GeminiImageRequest(BaseModel):
    path: str                        # TMDB file_path ('/abc.jpg') or absolute TVDB / fanart.tv / Apple TV URL
    operation: str = "remove_text"   # remove_text | extract_logo
    role: str = "poster"             # poster | backdrop — names a textless download like a gallery download
    image_size: str = "2K"           # 1K | 2K | 4K, Gemini's native output grid
    model: str | None = None         # one of gemini_image.MODELS; blank = default
    prompt: str | None = None        # blank = the operation's built-in prompt
    source: str = "tmdb"             # gallery tab the image came from; a kept result goes back onto it
    title: str = ""
    media_type: str = "movie"
    year: int | None = None
    tmdb_id: int | None = None
    tvdb_id: int | None = None
    imdb_id: str | None = None
    season: int | None = None


@router.get("/gemini-image/prompts")
def gemini_image_prompts() -> dict[str, dict[str, str]]:
    """The built-in prompts per operation (detailed = the server default, simple = the plain
    alternative), so the modal can show them and let the user edit or swap."""
    from services import gemini_image
    return {op: {"detailed": gemini_image.PROMPTS[op], "simple": gemini_image.SIMPLE_PROMPTS[op]}
            for op in gemini_image.OPERATIONS}


@router.post("/gemini-image")
def gemini_image_edit(request: GeminiImageRequest, db: Session = Depends(get_db)) -> JSONResponse:
    """Experimental: Gemini redraws a gallery image without its text, or lifts its title logo out
    as a white-on-transparent PNG. The result comes back inline (base64) for the modal to show
    and download."""
    from services import artwork_finder as af
    from services import gemini_image

    if not _is_export_ref_valid(request.path):
        raise HTTPException(status_code=400, detail="Invalid image path")
    operation = request.operation.strip().lower()
    if operation not in gemini_image.OPERATIONS:
        raise HTTPException(status_code=400, detail="operation must be remove_text or extract_logo")
    api_key = gemini_image.get_gemini_key(db)
    if not api_key:
        raise HTTPException(status_code=400,
                            detail="Gemini API key not configured. Set it in Settings → General → API Keys.")
    image_size = request.image_size.strip().upper()
    if image_size not in gemini_image.IMAGE_SIZES:
        raise HTTPException(status_code=400, detail="image_size must be 1K, 2K, or 4K")
    model = (request.model or "").strip() or gemini_image.DEFAULT_MODEL
    if model not in gemini_image.MODELS:
        raise HTTPException(status_code=400, detail="Unknown Gemini image model")
    prompt = (request.prompt or "").strip()
    if len(prompt) > gemini_image.MAX_PROMPT_CHARS:
        raise HTTPException(status_code=400, detail=f"prompt must be at most {gemini_image.MAX_PROMPT_CHARS} characters")
    role = "background" if request.role in ("background", "backdrop") else "poster"

    try:
        content = _fetch_tmdb_image_bytes(request.path, "")
    except HTTPException:
        raise
    except Exception as exc:
        raise _tmdb_raise_http("image download", exc=exc)
    if not content:
        raise HTTPException(status_code=502, detail="Failed to fetch the image.")
    kwargs = dict(api_key=api_key, model=model, image_size=image_size, prompt=prompt or None)
    try:
        if operation == "extract_logo":
            result = gemini_image.extract_logo(content, **kwargs)
        else:
            result = gemini_image.remove_text(
                content, min_size=gemini_image.POSTER_MIN_SIZE if role == "poster" else None, **kwargs)
    except gemini_image.GeminiError as exc:
        log_warning(LogTags.API, f"Gemini {operation} failed for {request.path}: {exc}")
        raise HTTPException(status_code=exc.status, detail=str(exc))
    except Exception as exc:
        log_error(LogTags.API, f"Gemini {operation} crashed for {request.path}: {exc}\n{traceback.format_exc()}")
        raise HTTPException(status_code=502, detail=f"Gemini call failed: {exc}")

    # A logo takes the canonical " - logo.png" name; a redraw keeps the gallery name + " - textless".
    if operation == "extract_logo":
        name_role, season, ext, suffix, fallback = "logo", None, ".png", "", "logo.png"
    else:
        name_role, season, ext, suffix, fallback = role, request.season, ".jpg", " - textless", "textless.jpg"
    filename = fallback
    title = request.title.strip()
    if title:
        media_type = (request.media_type or "").strip().lower()
        item = af.FinderItem(title=title, year=request.year, tmdb_id=request.tmdb_id, tvdb_id=request.tvdb_id,
                             imdb_id=(request.imdb_id or None),
                             media_type=media_type if media_type in TMDB_TYPES else "movie")
        stem, _ = os.path.splitext(af.build_download_filename(item, name_role, season, ext))
        filename = f"{stem}{suffix}{ext}"

    # Park the result server-side so Keep can turn it into a gallery tile without re-uploading it.
    source = request.source.strip().lower()
    gemini_kept.sweep()
    try:
        ref = gemini_kept.save_pending(
            result["image"], ext="png" if operation == "extract_logo" else "jpg",
            key=gemini_kept.item_key(request.tmdb_id, request.tvdb_id, title),
            meta={"role": "logo" if operation == "extract_logo" else role,
                  "source": source if source in BROWSE_SOURCES else "tmdb",
                  "season": None if operation == "extract_logo" else request.season,
                  "operation": operation, "width": result["width"], "height": result["height"],
                  "download_name": filename})
    except (OSError, ValueError) as exc:
        log_warning(LogTags.API, f"Could not park the Gemini result for keeping: {exc}")
        ref = ""
    log_user_action("Edited image with Gemini", operation=operation, path=request.path, model=model,
                    image_size=image_size, elapsed_seconds=result["elapsed_seconds"], filename=filename)
    return JSONResponse({
        "operation": operation,
        "ref": ref,
        "file_url": gemini_kept.file_url(ref) if ref else "",
        "image_base64": base64.b64encode(result["image"]).decode("ascii"),
        "mime_type": result["mime_type"],
        "width": result["width"], "height": result["height"],
        "output_width": result["output_width"], "output_height": result["output_height"],
        "model": model, "image_size": image_size,
        "elapsed_seconds": result["elapsed_seconds"],
        "filename": filename,
    })


class GeminiKeepRequest(BaseModel):
    ref: str


@router.post("/gemini-image/keep")
def gemini_image_keep(request: GeminiKeepRequest) -> JSONResponse:
    """Mark a parked result as kept so the maker card lists it as a gallery tile."""
    kept = gemini_kept.keep(request.ref) if gemini_kept.is_ref(request.ref) else None
    if kept is None:
        raise HTTPException(status_code=404, detail="That Gemini image is no longer available. Run it again.")
    log_user_action("Kept Gemini image", ref=request.ref)
    return JSONResponse(kept)


@router.get("/gemini-image/kept")
def gemini_image_kept(title: str = "", tmdb_id: int | None = None, tvdb_id: int | None = None) -> JSONResponse:
    """Kept results for one title, so the gallery shows them again after a reload."""
    return JSONResponse(gemini_kept.list_kept(gemini_kept.item_key(tmdb_id, tvdb_id, title)))


@router.delete("/gemini-image/kept")
def gemini_image_delete(ref: str) -> JSONResponse:
    deleted = gemini_kept.is_ref(ref) and gemini_kept.delete(ref)
    if deleted:
        log_user_action("Removed Gemini image", ref=ref)
    return JSONResponse({"deleted": bool(deleted)})


@router.get("/gemini-image/file")
def gemini_image_file(ref: str, download: int = 0) -> Response:
    """Serve a parked or kept result for the gallery, or as a download under its canonical name."""
    path = gemini_kept.ref_path(ref) if gemini_kept.is_ref(ref) else None
    if path is None or not path.is_file():
        raise HTTPException(status_code=404, detail="Gemini image not found")
    headers = {}
    if download:
        name = (gemini_kept.read_meta(path) or {}).get("download_name") or path.name
        headers["Content-Disposition"] = _content_disposition("attachment", name)
    return FileResponse(path, media_type=gemini_kept.MIME[path.suffix.lstrip(".")], headers=headers)


# ---------------------------------------------------------------------------
# Photoshop plugin download
# ---------------------------------------------------------------------------

_PS_PLUGIN_EXCLUDE_DIRS = {"test", "__pycache__"}


def _photoshop_plugin_dir() -> Path | None:
    """Locate the bundled UXP plugin folder: /app/photoshop-posterflow in the image,
    <repo>/photoshop-posterflow when running from a checkout."""
    here = Path(__file__).resolve()
    for base in (here.parents[1], here.parents[2]):
        candidate = base / "photoshop-posterflow"
        if (candidate / "manifest.json").exists():
            return candidate
    return None


@router.get("/photoshop-plugin.ccx")
def download_photoshop_plugin() -> Response:
    """The native Photoshop panel packaged as an installable .ccx (a zip of the plugin folder
    with manifest.json at its root). Offered from the PSD settings modal so users don't need
    GitHub; double-clicking the file installs it via Creative Cloud."""
    plugin_dir = _photoshop_plugin_dir()
    if plugin_dir is None:
        raise HTTPException(status_code=404, detail="Photoshop plugin files are not bundled in this build.")
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for path in sorted(plugin_dir.rglob("*")):
            if path.is_dir():
                continue
            rel = path.relative_to(plugin_dir)
            if rel.parts[0] in _PS_PLUGIN_EXCLUDE_DIRS or path.suffix == ".md":
                continue
            zf.write(path, rel.as_posix())
    return Response(
        content=buf.getvalue(),
        media_type="application/octet-stream",
        headers={"Content-Disposition": 'attachment; filename="posterflow-photoshop.ccx"'},
    )


# ---------------------------------------------------------------------------
# Photoshop open queue
# ---------------------------------------------------------------------------
# The browser can't launch Photoshop, so the native UXP panel polls this queue: the web UI
# enqueues an exported PSD here (instead of opening Photopea) and the panel downloads + opens it.
# In-memory on purpose — the app runs a single worker and an open-request is transient; a restart
# dropping pending opens is harmless (re-export re-queues).

_PS_OPEN_QUEUE: list[dict] = []
_PS_OPEN_QUEUE_LOCK = threading.Lock()
_PS_OPEN_TTL = 600.0   # seconds an unclaimed open request stays alive


class PhotoshopQueueRequest(BaseModel):
    filename: str      # "<name>.psd" as saved in the style's export folder
    style: str = ""    # CL2K/MM2K — folder routing for download and save-back
    name: str = ""     # display/base name (no extension); defaults to the filename stem


def _prune_ps_queue(now: float) -> None:
    _PS_OPEN_QUEUE[:] = [it for it in _PS_OPEN_QUEUE if now - it["ts"] < _PS_OPEN_TTL]


@router.post("/photoshop-queue")
def enqueue_photoshop_open(payload: PhotoshopQueueRequest, db: Session = Depends(get_db)) -> Response:
    """Queue an exported PSD for the Photoshop panel to open.

    The item carries a ready-to-fetch download URL: when a password is set, a signed file-scoped
    ?token=&exp= is minted (same mechanism as the Photopea files:[url] load) since the GET route
    authenticates by token, not Bearer. Re-queuing the same file+style replaces the pending entry.
    """
    _validate_psd_filename(payload.filename)
    style = _normalize_psd_style(payload.style)
    psd_url = f"/api/maker-tools/psd-exports/{quote(payload.filename)}?style={quote(style)}"
    minted = mint_psd_access_token(db, payload.filename)
    if minted:
        token, exp = minted
        psd_url += f"&token={token}&exp={exp}"
    now = time.time()
    with _PS_OPEN_QUEUE_LOCK:
        _prune_ps_queue(now)
        _PS_OPEN_QUEUE[:] = [it for it in _PS_OPEN_QUEUE if not (it["filename"] == payload.filename and it["style"] == style)]
        _PS_OPEN_QUEUE.append({
            "filename": payload.filename,
            "style": style,
            "name": (payload.name or payload.filename[:-4]).strip(),
            "psd_url": psd_url,
            "ts": now,
        })
        pending = len(_PS_OPEN_QUEUE)
    log_user_action("Queued PSD for Photoshop", filename=payload.filename, style=style)
    return JSONResponse({"queued": True, "pending": pending})


@router.get("/photoshop-queue")
def poll_photoshop_queue(client: str = "") -> Response:
    """Return and CLAIM every pending open request (the poll empties the queue).

    Polled by the Photoshop panel every few seconds while it is open. First poller wins a given
    item, so an export is only ever opened once even with several Photoshop machines connected.
    """
    now = time.time()
    with _PS_OPEN_QUEUE_LOCK:
        _prune_ps_queue(now)
        items = [{k: it[k] for k in ("filename", "style", "name", "psd_url")} for it in _PS_OPEN_QUEUE]
        _PS_OPEN_QUEUE.clear()
    if items:
        log_user_action("Photoshop panel claimed queued PSDs", count=len(items), client=client or "unknown")
    return JSONResponse({"items": items})
