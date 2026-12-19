"""A library's listing, read once by a client and listed from that read for a while."""

import threading
import time
from dataclasses import replace
from typing import Callable, Dict, List, Optional, Tuple

from util.media_server.types import MediaServerItem

KEPT_READ_AGE = 900  # seconds a library's kept read is listed from; an older one is read whole again


class KeptListings:
    """One client's library listings. A job lists a library more than once (the upload index,
    then the overlay engine): the later listings come from the first read, so the server is not
    asked again. A read is no longer listed from once the client changed anything in its
    library, or after KEPT_READ_AGE. Every caller gets items of its own, as they were read."""

    def __init__(self, gave_up: Callable[[], int]) -> None:
        self._gave_up = gave_up  # the client's count of requests it gave up on
        self._kept: Dict[Tuple[str, str], Tuple[float, List[MediaServerItem]]] = {}  # (library, what of it) → when read, the items
        self._changes = 0  # changes the client made on the server
        self._guard = threading.Lock()

    def kept(self, library: str, what: str = "") -> Optional[List[MediaServerItem]]:
        """The library's kept read; None when there is none to list from."""
        with self._guard:
            read_at, items = self._kept.get((library, what)) or (0.0, None)
            if items is None or time.monotonic() - read_at > KEPT_READ_AGE:
                self._kept.pop((library, what), None)
                return None
        return [replace(item) for item in items]

    def listed(self, library: str, read: Callable[[], List[MediaServerItem]], what: str = "") -> List[MediaServerItem]:
        """The library's items: from its kept read, else read now and kept."""
        items = self.kept(library, what)
        if items is not None:
            return items
        with self._guard:
            changes = self._changes
        gave_up, read_at = self._gave_up(), time.monotonic()
        items = read()
        with self._guard:
            # A read cut short is no answer, and one a change landed in may not hold it: neither is kept
            if self._gave_up() == gave_up and self._changes == changes:
                self._kept[(library, what)] = (read_at, [replace(item) for item in items])
        return items

    def changed(self, library: Optional[str] = None) -> None:
        """The client changed something in this library (in any of them, when it cannot say
        which): call it once the change is over, whether it went through or not."""
        with self._guard:
            self._changes += 1
            for key in [k for k in self._kept if library is None or k[0] == library]:
                del self._kept[key]
