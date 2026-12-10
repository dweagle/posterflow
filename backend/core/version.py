"""The app's version. Loads nothing else from the app, so any file can ask for it."""
import os
import subprocess  # nosec B404 - used only for a hardcoded git command
from pathlib import Path

_BACKEND = Path(__file__).resolve().parent.parent


def _load_app_base_version() -> str:
    version_file = _BACKEND.parent / "VERSION"
    try:
        value = version_file.read_text(encoding="utf-8").strip()
        return value or "0.1.0"
    except Exception:
        return "0.1.0"


APP_BASE_VERSION = _load_app_base_version()


def get_app_version() -> str:
    """Get app version with optional branch suffix."""
    ci_branch = os.getenv("BRANCH")
    if ci_branch:
        return f"{APP_BASE_VERSION}.{ci_branch}"

    try:
        branch = (
            subprocess.check_output(  # nosec B603 B607 - hardcoded git args, no user input
                ["git", "rev-parse", "--abbrev-ref", "HEAD"],
                stderr=subprocess.DEVNULL,
                cwd=_BACKEND,
            )
            .decode()
            .strip()
        )
        return f"{APP_BASE_VERSION}.{branch}"
    except Exception:
        return APP_BASE_VERSION
