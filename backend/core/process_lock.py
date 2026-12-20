"""A lock every Posterflow process shares: the web app, and each job run in a process of its own."""
import fcntl
from contextlib import contextmanager
from typing import Iterator

from core.config import settings


@contextmanager
def held_by_one(name: str) -> Iterator[None]:
    """Hold the lock of this name. Whoever asks for it meanwhile, on another thread or in another
    Posterflow process, waits until it is let go. A process that ends lets go of what it held."""
    folder = settings.config_dir / "locks"
    folder.mkdir(parents=True, exist_ok=True)
    with open(folder / f"{name}.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)
