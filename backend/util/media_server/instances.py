from typing import Any, Dict, Optional
from urllib.parse import quote

from util.media_server.types import CAP_TAGGED_IMAGES, SERVER_TYPE_LABELS, servers_with


def instance_type(instance: Dict[str, Any]) -> str:
    """Media server type of an instance config entry; absent field = plex (legacy configs)."""
    try:
        return str(instance.get("type") or "plex").strip().lower() or "plex"
    except AttributeError:
        return "plex"


def is_plex_instance(instance: Dict[str, Any]) -> bool:
    return instance_type(instance) == "plex"


def is_jellyfin_instance(instance: Dict[str, Any]) -> bool:
    return instance_type(instance) == "jellyfin"


def is_tofa_instance(instance: Dict[str, Any]) -> bool:
    return instance_type(instance) == "tofa"


# Servers that hold one image per item and tag it in their listings, a new tag with every upload
TAGGED_IMAGE_SERVERS = servers_with(CAP_TAGGED_IMAGES)


def server_type_label(server_type: str) -> str:
    """Display name for a server type: "Plex" / "Jellyfin" / "Tofa" (unknown types capitalized)."""
    normalized = str(server_type or "").strip().lower()
    return SERVER_TYPE_LABELS.get(normalized, normalized.capitalize() or "Server")


def server_label(server_type: str, name: Optional[str]) -> str:
    """Log/display label: "Plex 'name'" / "Jellyfin 'name'" (type alone when the name adds nothing)."""
    label = server_type_label(server_type)
    cleaned = str(name or "").strip()
    if cleaned and cleaned.lower() != label.lower():
        return f"{label} '{cleaned}'"
    return label


def instance_label(instance: Dict[str, Any]) -> str:
    """server_label() for an instance config dict."""
    try:
        name = instance.get("name")
    except AttributeError:
        name = None
    return server_label(instance_type(instance), name)


def thumb_proxy_url(instance_name: str, thumb_path: Optional[str]) -> Optional[str]:
    """Backend proxy URL for a server-relative image path (display-only, never published)."""
    if not thumb_path:
        return None
    return (
        f"/api/posterflow/asset-upload/plex-thumb"
        f"?instance={quote(str(instance_name), safe='')}&key={quote(str(thumb_path), safe='')}"
    )
