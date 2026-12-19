"""What every Posterflow process sets up before it works: the web app, and a job run in a process of its own."""
import ctypes
from pathlib import Path
from typing import Optional, Tuple

import setproctitle
from sqlalchemy.orm import Session

from core.config import settings
from core.logging import LogTags, log_debug
from models.setting import get_setting_value


def set_process_name(name: str) -> None:
    """Set the process title for resource monitors.

    - argv[0] via setproctitle (htop, GNOME System Monitor, ps aux)
    - kernel comm name via prctl PR_SET_NAME (/proc/self/comm, max 15 chars)
    """
    setproctitle.setproctitle(name)
    try:
        libc = ctypes.CDLL("libc.so.6")
        result = libc.prctl(15, ctypes.c_char_p(name.encode("utf-8")[:15]), 0, 0, 0)
        if result != 0:
            log_debug(LogTags.STARTUP, f"prctl returned non-zero setting process name to '{name}'")
    except Exception as e:
        log_debug(LogTags.STARTUP, f"prctl process name skipped: {e}")


def pin_plex_client_identity() -> None:
    """Give Plex one client identity for every Posterflow process. plexapi's own default is the
    container's MAC and hostname, which change on a rebuild and register a new device in Plex each time."""
    import plexapi

    plexapi.X_PLEX_IDENTIFIER = "posterflow"
    plexapi.X_PLEX_PRODUCT = "Posterflow"
    plexapi.X_PLEX_DEVICE_NAME = "Posterflow"
    plexapi.BASE_HEADERS.update({
        "X-Plex-Client-Identifier": "posterflow",
        "X-Plex-Product": "Posterflow",
        "X-Plex-Device-Name": "Posterflow",
    })


def restore_storage_paths(db: Session) -> Tuple[bool, bool]:
    """Point this process at the saved poster and artwork folders. Returns whether each is a custom one."""
    poster = (get_setting_value(db, "gdrive_storage_path") or "").strip()
    if poster:
        settings.gdrive_dir = Path(poster)
    artwork = (get_setting_value(db, "artwork_gdrive_storage_path") or "").strip()
    if artwork:
        settings.artwork_gdrive_dir = Path(artwork)
    return bool(poster), bool(artwork)


def saved_debug(db: Session) -> Optional[bool]:
    """The saved debug switch, or None when it was never saved."""
    saved = get_setting_value(db, "debug_enabled")
    return None if saved is None else saved.strip().lower() == "true"
