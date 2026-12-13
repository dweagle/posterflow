"""Which layer leans on which: the routes in api/ call the code below them, and that code does not reach back up.
And each address has one route."""
import ast
import re
from pathlib import Path

from fastapi import APIRouter

BACKEND = Path(__file__).resolve().parent.parent
BELOW_THE_ROUTES = ("core", "models", "modules", "services", "util")

# What still reaches up into the routes; an entry goes when its code moves down
KNOWN_IMPORTS_OF_THE_ROUTES = {
    "modules/artwork_pull.py": ["api.idarr"],  # the name the IDarr settings are saved under
    "services/artwork_finder.py": ["api.idarr"],  # the same name
    "util/api_contract.py": ["api"],  # the writer of the typed API contract reads the routes on purpose
}


def _files_below_the_routes() -> list[Path]:
    return sorted(path for folder in BELOW_THE_ROUTES for path in (BACKEND / folder).rglob("*.py"))


def _imports_of_the_routes(path: Path) -> list[str]:
    found = set()
    for node in ast.walk(ast.parse(path.read_text())):
        names = [alias.name for alias in node.names] if isinstance(node, ast.Import) else []
        if isinstance(node, ast.ImportFrom) and not node.level:
            names = [node.module or ""]
        found.update(name for name in names if name == "api" or name.startswith("api."))
    return sorted(found)


def test_nothing_below_the_routes_imports_them_but_the_known_few():
    found = {str(path.relative_to(BACKEND)): _imports_of_the_routes(path) for path in _files_below_the_routes()}
    found = {path: names for path, names in found.items() if names}
    changed = {
        path: {"found": found.get(path, []), "known": KNOWN_IMPORTS_OF_THE_ROUTES.get(path, [])}
        for path in sorted(set(found) | set(KNOWN_IMPORTS_OF_THE_ROUTES))
        if found.get(path, []) != KNOWN_IMPORTS_OF_THE_ROUTES.get(path, [])
    }

    assert not changed, (
        "Code below the routes imports from api/. Move what it needs down to where both can read it; "
        f"drop an entry of KNOWN_IMPORTS_OF_THE_ROUTES whose import is gone: {changed}"
    )


def test_only_a_route_answers_with_an_http_error():
    found = [str(path.relative_to(BACKEND)) for path in _files_below_the_routes() if re.search(r"\bHTTPException\b", path.read_text())]

    assert not found, f"Code below the routes raises its own error; the route turns it into the HTTP answer: {found}"


def test_no_address_is_answered_by_two_routes():
    import main

    routers = [value for value in vars(main).values() if isinstance(value, APIRouter)]
    assert len(routers) == (BACKEND / "main.py").read_text().count("app.include_router("), "main.py mounts a router this test cannot see"
    answered: dict[str, list[str]] = {}
    for route in (route for router in routers for route in router.routes):
        for method in getattr(route, "methods", None) or ():
            answered.setdefault(f"{method} {route.path}", []).append(f"{route.endpoint.__module__}.{route.endpoint.__name__}")
    twice = {address: by for address, by in answered.items() if len(by) > 1}

    assert not twice, f"Two routes answer one address and only the first is ever reached: {twice}"
