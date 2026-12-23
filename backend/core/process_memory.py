"""Memory this process has freed, handed back to the system."""
import ctypes
import sys
from typing import Any, Optional


def _c_library_trim() -> Optional[Any]:
    """glibc's malloc_trim, or None where the C library is another one."""
    if not sys.platform.startswith("linux"):
        return None
    try:
        return ctypes.CDLL("libc.so.6").malloc_trim
    except (OSError, AttributeError):
        return None


_trim = _c_library_trim()


def hand_back_memory() -> None:
    """Give the system what this process has freed: after image work the C library keeps most of it."""
    if _trim is not None:
        _trim(0)
