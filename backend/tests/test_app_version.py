"""The app's version has one home, and asking for it never loads main.py."""
import ast
from pathlib import Path

from core import version

BACKEND = Path(__file__).resolve().parent.parent


def _loads_main(source: str) -> bool:
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.ImportFrom) and node.module == "main" and not node.level:
            return True
        if isinstance(node, ast.Import) and any(alias.name == "main" for alias in node.names):
            return True
    return False


def test_nothing_in_the_app_loads_the_main_file():
    """The app runs main.py as the program, so loading it by name runs the whole file a second time."""
    sources = [path for path in sorted(BACKEND.rglob("*.py")) if "tests" not in path.relative_to(BACKEND).parts]
    assert [path.relative_to(BACKEND).as_posix() for path in sources if _loads_main(path.read_text(encoding="utf-8"))] == []


def test_the_version_is_the_version_file():
    assert version.APP_BASE_VERSION == (BACKEND.parent / "VERSION").read_text(encoding="utf-8").strip()


def test_a_build_branch_is_added_to_the_version(monkeypatch):
    monkeypatch.setenv("BRANCH", "nightly")
    assert version.get_app_version() == f"{version.APP_BASE_VERSION}.nightly"
