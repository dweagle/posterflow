"""The typed API routes. Writes the frontend's types for them from the backend's own models.

After changing a typed route or one of its models, run from backend/:  python -m util.api_contract
"""

import json
import re
from pathlib import Path
from typing import Any, Iterable

from fastapi import APIRouter
from fastapi.openapi.utils import get_openapi

from api import artwork_drives, artwork_finder, asset_manager, asset_rename, asset_upload, auth, backup, community, community_maker, database, drives, idarr, job_logs, jobs, logs, maker_export, maker_gemini, maker_images, maker_monitor, maker_photoshop, maker_poster_check, maker_search, overlays, poster_reminders, schedules, scripts, settings, setup, stats, test, tools

# The routers whose routes the frontend calls by type. A router joins by being listed here
TYPED_ROUTERS: tuple[APIRouter, ...] = (
    poster_reminders.router, schedules.router, jobs.router, maker_search.router, maker_poster_check.router, setup.router,
    maker_monitor.router, maker_images.router, job_logs.router, logs.router, scripts.router, auth.router,
    asset_rename.router, database.router, test.router, backup.router, maker_gemini.router, maker_photoshop.router, community_maker.router,
    stats.router, drives.router, artwork_drives.router, tools.router, community.router, maker_export.router, artwork_finder.router,
    settings.router, overlays.router, idarr.router, asset_upload.router, asset_manager.router,
)
# Routes of a typed router that answer a file, take one, pass on another service's answer, or are another service's to call. The frontend writes their address itself
NOT_TYPED: tuple[str, ...] = (
    "GET /api/artwork-finder/apple-image-proxy",
    "GET /api/artwork-finder/fanart-image-proxy",
    "GET /api/artwork-finder/gracenote-image-proxy",
    "GET /api/artwork-finder/local-image",
    "GET /api/artwork-finder/tmdb-download",
    "GET /api/backup/",
    "POST /api/backup/",
    "GET /api/community/claim-index",
    "GET /api/community/lists",
    "POST /api/community/lists",
    "GET /api/community/requests",
    "GET /api/idarr/pending-matches/source-image",
    "POST /api/idarr/upload",
    "GET /api/job-logs/{job_type}/{filename}/download",
    "PUT /api/maker-tools/background-exports/{filename}",
    "POST /api/maker-tools/community/{where}/{row_id}/complete",
    "PUT /api/maker-tools/community/{where}/{row_id}/posters/{filename}",
    "POST /api/maker-tools/community/{where}/{row_id}/upload-files",
    "GET /api/maker-tools/gemini-image/file",
    "PUT /api/maker-tools/image-exports/{filename}",
    "PUT /api/maker-tools/logo-exports/{filename}",
    "GET /api/maker-tools/photoshop-plugin.ccx",
    "GET /api/maker-tools/poster-exports/{filename}",
    "PUT /api/maker-tools/poster-exports/{filename}",
    "GET /api/maker-tools/psd-exports/{filename}",
    "PUT /api/maker-tools/psd-exports/{filename}",
    "PUT /api/maker-tools/squareart-exports/{filename}",
    "GET /api/maker-tools/tmdb/image-proxy",
    "POST /api/maker-tools/tmdb/psd-export",
    "GET /api/maker-tools/tvdb/image-proxy",
    "POST /api/overlays/badges",
    "GET /api/overlays/badges/{image_id}",
    "GET /api/overlays/export",
    "GET /api/overlays/images/{type_key}/{key}",
    "POST /api/overlays/images/{type_key}/{key}",
    "POST /api/overlays/import",
    "POST /api/overlays/import/read",
    "POST /api/overlays/preview",
    "GET /api/posterflow/asset-upload/plex-thumb",
    "GET /api/posterflow/asset-upload/upload-cache/export",
    "POST /api/posterflow/asset-upload/webhook",
    "POST /api/posterflow/asset-upload/webhook/jellyfin",
    "POST /api/posterflow/asset-upload/webhook/plex",
    "POST /api/posterflow/asset-upload/webhook/tofa",
    "POST /api/posterflow/border-replacer/overlays/upload",
    "GET /api/posterflow/border-replacer/overlays/{name}/image",
    "GET /api/posterflow/border-replacer/preview",
    "GET /api/posterflow/drive-image",
    "POST /api/settings/service-account/upload",
    "GET /api/stats/artwork/{artwork_id}/image",
    "GET /api/stats/posters/{poster_id}/image",
)
# Routes of a typed router that wait their turn, so a big file can join a group of routes at a time. Until then the frontend writes their address itself
NOT_YET_TYPED: tuple[str, ...] = (
    "GET /api/posterflow/auto-run-border",
    "POST /api/posterflow/auto-run-border",
    "GET /api/posterflow/auto-run-cleanup",
    "POST /api/posterflow/auto-run-cleanup",
    "POST /api/posterflow/detect-unmatched",
    "GET /api/posterflow/flow/config",
    "POST /api/posterflow/flow/config",
    "POST /api/posterflow/flow/run",
    "GET /api/posterflow/manual-media",
    "POST /api/posterflow/manual-media",
    "DELETE /api/posterflow/manual-media/{entry_id}",
    "GET /api/posterflow/scan",
    "GET /api/posterflow/stats",
    "GET /api/posterflow/stats/items",
    "GET /api/posterflow/unmatched-ignore-items",
    "POST /api/posterflow/unmatched-ignore-items",
    "POST /api/posterflow/unmatched-ignore-items/remove",
    "POST /api/posterflow/unmatched-match-report",
    "GET /api/posterflow/unmatched-match-report/{job_id}",
    "GET /api/posterflow/unmatched-stats",
    "POST /api/posterflow/unmatched-tmdb-search",
    "GET /api/posterflow/workflows",
    "POST /api/posterflow/workflows",
    "DELETE /api/posterflow/workflows/{workflow_id}",
    "PUT /api/posterflow/workflows/{workflow_id}",
)
# Every route of a typed router the writer leaves out, for good or for now
LEFT_OUT = NOT_TYPED + NOT_YET_TYPED

OUTPUT = Path(__file__).resolve().parents[2] / "frontend" / "src" / "api" / "generated" / "apiTypes.ts"
HEADER = (
    "// Generated from the backend's models by backend/util/api_contract.py. Do not edit by hand.\n"
    "// After changing a typed route, run from backend/:  python -m util.api_contract\n"
)
# FastAPI's own models for a refused request. The frontend reads those errors in one place
ERROR_MODELS = ("HTTPValidationError", "ValidationError")
METHODS = ("get", "post", "put", "patch", "delete")
SIMPLE_TYPES = {"string": "string", "integer": "number", "number": "number", "boolean": "boolean", "null": "null"}
# Words in a schema that say nothing about its type
NOTES = {"title", "description", "default", "examples"}


class Unsupported(ValueError):
    """Something in a typed route this writer has no TypeScript for."""


def _literal(value: Any) -> str:
    if isinstance(value, str):
        return "'" + value.replace("\\", "\\\\").replace("'", "\\'") + "'"
    return json.dumps(value)


def _field_name(name: str) -> str:
    return name if re.fullmatch(r"[A-Za-z_$][\w$]*", name) else _literal(name)


def _model_name(name: str) -> str:
    """A model's name as a TypeScript name. FastAPI joins a model's two shapes to its name with a dash."""
    cleaned = name.replace("-", "")
    if not re.fullmatch(r"[A-Za-z_]\w*", cleaned):
        raise Unsupported(f"{name}: not a name TypeScript can use")
    return cleaned


def _ts(schema: dict[str, Any], where: str) -> str:
    """The TypeScript for one piece of a JSON schema."""
    if "$ref" in schema:
        return _model_name(schema["$ref"].rsplit("/", 1)[-1])
    if "enum" in schema:
        return " | ".join(_literal(value) for value in schema["enum"])
    if "const" in schema:
        return _literal(schema["const"])
    for choice in ("anyOf", "oneOf"):
        if choice in schema:
            # A whole number and a decimal are both `number`: each type is said once
            return " | ".join(dict.fromkeys(_ts(option, where) for option in schema[choice]))
    if len(schema.get("allOf", ())) == 1:
        return _ts(schema["allOf"][0], where)
    kind = schema.get("type")
    if kind == "array" and "prefixItems" not in schema:
        item = _ts(schema.get("items", {}), where)
        return f"({item})[]" if " | " in item else f"{item}[]"
    if kind == "object":
        if "properties" in schema:
            return "{ " + "; ".join(_fields(schema, where)) + " }"
        extra = schema.get("additionalProperties")
        return f"Record<string, {_ts(extra, where) if isinstance(extra, dict) else 'unknown'}>"
    if kind in SIMPLE_TYPES and schema.get("format") != "binary":
        return SIMPLE_TYPES[kind]
    if not set(schema) - NOTES:
        return "unknown"
    raise Unsupported(f"{where}: no TypeScript for {json.dumps(schema)[:200]}")


def _fields(schema: dict[str, Any], where: str) -> list[str]:
    required = set(schema.get("required", ()))
    return [
        f"{_field_name(name)}{'' if name in required else '?'}: {_ts(body, f'{where}.{name}')}"
        for name, body in schema["properties"].items()
    ]


def _model(name: str, schema: dict[str, Any]) -> str:
    if schema.get("type") == "object" and "properties" in schema:
        return f"export interface {name} {{\n" + "".join(f"  {field}\n" for field in _fields(schema, name)) + "}\n"
    return f"export type {name} = {_ts(schema, name)}\n"


def _says_nothing(schema: dict[str, Any]) -> bool:
    """No return type at all, a plain dict of anything, or a list of either."""
    if schema.get("type") == "array":
        return _says_nothing(schema.get("items", {}))
    if schema.get("type") == "object":
        return "properties" not in schema and not isinstance(schema.get("additionalProperties"), dict)
    return not set(schema) - NOTES


def _answer(operation: dict[str, Any], where: str) -> str:
    """What a route answers when all goes well."""
    codes = sorted(code for code in operation["responses"] if code.startswith("2"))
    if not codes:
        raise Unsupported(f"{where}: no answer for a request that goes well")
    content = operation["responses"][codes[0]].get("content")
    if content is None:
        return "void"
    if set(content) != {"application/json"}:
        raise Unsupported(f"{where}: only JSON answers are typed, this route answers {sorted(content)}")
    schema = content["application/json"].get("schema", {})
    if _says_nothing(schema):
        raise Unsupported(f"{where}: the route does not say what it answers; give it a model as its return type")
    return _ts(schema, f"{where} answer")


def _parameter(parameter: dict[str, Any], where: str) -> str:
    name = parameter["name"]
    return f"{_field_name(name)}{'' if parameter.get('required') else '?'}: {_ts(parameter['schema'], f'{where} {name}')}"


def _route(method: str, path: str, operation: dict[str, Any]) -> str:
    where = f"{method.upper()} {path}"
    parameters = operation.get("parameters", ())
    elsewhere = sorted({parameter["in"] for parameter in parameters} - {"path", "query"})
    if elsewhere:
        raise Unsupported(f"{where}: only path and query parameters are typed, this route reads {elsewhere}")
    parts = []
    for place in ("path", "query"):
        found = [parameter for parameter in parameters if parameter["in"] == place]
        if found:
            fields = "; ".join(_parameter(parameter, where) for parameter in found)
            optional = "" if any(parameter.get("required") for parameter in found) else "?"
            parts.append(f"{place}{optional}: {{ {fields} }}")
    body = operation.get("requestBody")
    if body:
        if set(body["content"]) != {"application/json"}:
            raise Unsupported(f"{where}: only JSON bodies are typed, this route takes {sorted(body['content'])}")
        parts.append(f"body{'' if body.get('required') else '?'}: {_ts(body['content']['application/json']['schema'], f'{where} body')}")
    parts.append(f"response: {_answer(operation, where)}")
    return f"  '{where}': {{ {'; '.join(parts)} }}\n"


def route_names(route: Any) -> set[str]:
    """A route's names, as "GET /api/...". A socket has none."""
    return {f"{method} {route.path}" for method in getattr(route, "methods", None) or ()}


def _description(routers: Iterable[APIRouter], left_out: Iterable[str]) -> dict[str, Any]:
    left_out = set(left_out)
    routes = [route for router in routers for route in router.routes if not route_names(route) & left_out]
    return get_openapi(title="PosterFlow", version="0", routes=routes)


def typed_routes(routers: Iterable[APIRouter] = TYPED_ROUTERS, left_out: Iterable[str] = LEFT_OUT) -> list[str]:
    """Every typed route by name, as "GET /api/...", in the order the frontend file lists them."""
    found = []
    for path, operations in sorted(_description(routers, left_out)["paths"].items()):
        untyped = sorted(set(operations) - set(METHODS))
        if untyped:
            raise Unsupported(f"{path}: no types for a {untyped[0].upper()} route")
        found += [f"{method.upper()} {path}" for method in METHODS if method in operations]
    return found


def render(routers: Iterable[APIRouter] = TYPED_ROUTERS, left_out: Iterable[str] = LEFT_OUT) -> str:
    """The frontend's types file for the typed routes."""
    routers, left_out = tuple(routers), tuple(left_out)
    description = _description(routers, left_out)
    # Routes first: what a route cannot have typed is said of the route, not of a model it uses
    routes = "".join(
        _route(method, path, description["paths"][path][method.lower()])
        for method, path in (route.split(" ", 1) for route in typed_routes(routers, left_out))
    )
    models = {_model_name(name): body for name, body in description.get("components", {}).get("schemas", {}).items() if name not in ERROR_MODELS}
    blocks = [HEADER] + [_model(name, models[name]) for name in sorted(models)]
    blocks.append(f"// Every typed route: what it takes and what it answers\nexport interface ApiRoutes {{\n{routes}}}\n")
    return "\n".join(blocks)


if __name__ == "__main__":
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(render())
    print(f"wrote {OUTPUT}")
