"""How Asset Upload tells whether the poster a media server shows is still the one it sent.
Jellyfin's listing carries an image tag (a hash of the image, so a different tag is a
different image and no tag is no image), and Tofa's the image's path, which is new with
every upload. Plex's listing only carries a thumb path whose
timestamp any metadata refresh bumps, so a change there means "ask which poster is selected":
Plex names uploads 'upload://posters/<sha1 of the bytes>', which the placed file reproduces."""

from __future__ import annotations

from typing import Any, Optional

from util.media_server.plex import NO_IMAGE_SELECTED

# stable_poster_key's answer when Plex shows no poster at all for the item
PLEX_NO_POSTER = f"plex:{NO_IMAGE_SELECTED}"


TAG_PREFIXES = ("jf:", "tofa:")


def is_image_tag(hint: str) -> bool:
    """Is this hint the image itself (a Jellyfin or Tofa tag), so that another one is another image?"""
    return str(hint or "").startswith(TAG_PREFIXES)


def _listing_tag(item: Any) -> Optional[str]:
    """The tag a listing carries for the item's image: 'jf:<tag>' on Jellyfin, 'tofa:<image
    path>' on Tofa ('' = no image). None on Plex, whose listing has none."""
    native = getattr(item, "native", None)
    if not isinstance(native, dict):
        return None
    tag = getattr(item, "image_tag", None)
    if tag is not None:
        return str(tag)
    primary = (native.get("ImageTags") or {}).get("Primary")
    return f"jf:{primary}" if primary else ""


def poster_key(item: Any) -> str:
    """The cheap change hint from the library listing: 'jf:<tag>' on Jellyfin and 'tofa:<image
    path>' on Tofa ('' = no image), the thumb path on Plex ('' = no poster at all)."""
    tag = _listing_tag(item)
    return tag if tag is not None else str(getattr(item, "thumb_path", "") or "")


def stable_poster_key(item: Any) -> str:
    """An identity that only changes when the poster image changes: Jellyfin's or Tofa's tag,
    or the key of the poster Plex has selected ('plex:upload://posters/<sha1>' for one of ours,
    PLEX_NO_POSTER when none is). '' when the server cannot say."""
    tag = _listing_tag(item)
    if tag is not None:
        return tag
    native = getattr(item, "native", None)
    posters = getattr(native, "posters", None)
    if not callable(posters):
        # Library listings carry no plexapi object: the owning client looks the selected poster up.
        lookup = getattr(getattr(item, "client", None), "selected_poster_key", None)
        key = lookup(item) if callable(lookup) else ""
        return f"plex:{key}" if key else ""
    try:
        for poster in posters():
            if getattr(poster, "selected", False):
                return f"plex:{getattr(poster, 'ratingKey', None) or getattr(poster, 'key', '') or ''}"
    except Exception:
        return ""
    return PLEX_NO_POSTER


def upload_sha(stable_key: str) -> str:
    """The sha1 Plex named an upload by ('upload://posters/<sha1>'; season posters carry a
    'seasons/<n>/' segment, so only the last piece counts). '' for a provider image."""
    key = stable_key or ""
    if "upload://" not in key:
        return ""
    return key.split("upload://", 1)[1].rstrip("/").rsplit("/", 1)[-1]
