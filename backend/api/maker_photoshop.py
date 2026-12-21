"""The maker tools' Photoshop routes: the panel's plugin as a download, and the queue of exported PSDs the panel opens."""
import threading
import time
import zipfile
from io import BytesIO
from pathlib import Path
from typing import Literal
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel
from sqlalchemy.orm import Session

from api.maker_export import _normalize_psd_style, _validate_psd_filename
from core.auth import mint_psd_access_token
from core.logging import log_user_action
from database import get_db
from util.poster_styles import POSTER_STYLES

router = APIRouter(prefix="/api/maker-tools", tags=["maker-tools"])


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


class PhotoshopQueued(BaseModel):
    queued: bool
    pending: int       # files waiting for the panel, this one included


class QueuedPsd(BaseModel):
    filename: str
    style: Literal[*POSTER_STYLES]
    name: str
    psd_url: str       # ready to fetch, signed when a password is set


class PhotoshopQueue(BaseModel):
    items: list[QueuedPsd]


def _prune_ps_queue(now: float) -> None:
    _PS_OPEN_QUEUE[:] = [it for it in _PS_OPEN_QUEUE if now - it["ts"] < _PS_OPEN_TTL]


@router.post("/photoshop-queue")
def enqueue_photoshop_open(payload: PhotoshopQueueRequest, db: Session = Depends(get_db)) -> PhotoshopQueued:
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
    return PhotoshopQueued(queued=True, pending=pending)


@router.get("/photoshop-queue")
def poll_photoshop_queue(client: str = "") -> PhotoshopQueue:
    """Return and CLAIM every pending open request (the poll empties the queue).

    Polled by the Photoshop panel every few seconds while it is open. First poller wins a given
    item, so an export is only ever opened once even with several Photoshop machines connected.
    """
    now = time.time()
    with _PS_OPEN_QUEUE_LOCK:
        _prune_ps_queue(now)
        items = [QueuedPsd(filename=it["filename"], style=it["style"], name=it["name"], psd_url=it["psd_url"]) for it in _PS_OPEN_QUEUE]
        _PS_OPEN_QUEUE.clear()
    if items:
        log_user_action("Photoshop panel claimed queued PSDs", count=len(items), client=client or "unknown")
    return PhotoshopQueue(items=items)
