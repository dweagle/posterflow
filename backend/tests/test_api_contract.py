"""The frontend calls the typed routes by the backend's own models. These fail when the generated types fall behind, or a typed route is called around them."""

import re
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional, get_args

import pytest
from fastapi import APIRouter, Header, UploadFile
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel
from typing_extensions import NotRequired, TypedDict, get_type_hints, is_typeddict

from util.api_contract import LEFT_OUT, NOT_TYPED, NOT_YET_TYPED, OUTPUT, TYPED_ROUTERS, Unsupported, render, route_names, typed_routes
from util.api_models import AnswerModel

FRONTEND = Path(__file__).resolve().parent.parent.parent / "frontend" / "src"
# An address written in frontend code, with or without the method that makes it a typed route's name
WRITTEN_ADDRESS = re.compile(r"""(['"`])((?:[A-Z]+ )?/api/[^'"`]*)\1""")
# The frontend's own call for each method, which is how it calls a route left out
HAND_CALLS = {"getData": "GET", "postData": "POST", "putData": "PUT", "patchData": "PATCH", "deleteData": "DELETE"}


class Part(BaseModel):
    name: str
    size: Optional[float] = None


class Thing(BaseModel):
    id: int
    state: Literal["on", "off"]
    parts: List[Part]
    counts: Dict[str, int]
    extra: Dict[str, Any]
    spare: Optional[Part]


def _things() -> APIRouter:
    router = APIRouter(prefix="/api/things")

    @router.get("/{thing_id}/parts")
    def parts(thing_id: int, limit: int = 10, name: Optional[str] = None) -> List[Part]: ...

    @router.patch("/{thing_id}")
    def change(thing_id: str, part: Part, force: bool) -> Thing: ...

    @router.delete("/{thing_id}", status_code=204)
    def remove(thing_id: int) -> None: ...

    return router


class Reading(TypedDict):
    value: int | float
    unit: NotRequired[str]


class Gauge(BaseModel):
    readings: List[Reading]


def _gauges() -> APIRouter:
    router = APIRouter(prefix="/api/gauges")

    @router.get("")
    def read() -> Gauge: ...

    return router


class Knob(AnswerModel):
    name: str
    level: int = 5


def _knobs() -> APIRouter:
    router = APIRouter(prefix="/api/knobs")

    @router.get("")
    def read() -> Knob | None: ...

    @router.post("")
    def save(knob: Knob) -> Knob: ...

    return router


def _no_return_type(router: APIRouter) -> None:
    @router.get("")
    def route(): ...


def _dict_of_anything(router: APIRouter) -> None:
    @router.get("")
    def route() -> Dict[str, Any]: ...


def _list_of_dicts_of_anything(router: APIRouter) -> None:
    @router.get("")
    def route() -> List[Dict[str, Any]]: ...


def _text_answer(router: APIRouter) -> None:
    @router.get("", response_class=PlainTextResponse)
    def route() -> str: ...


def _header(router: APIRouter) -> None:
    @router.get("")
    def route(x_token: str = Header()) -> Part: ...


def _file_upload(router: APIRouter) -> None:
    @router.post("")
    def route(file: UploadFile) -> Part: ...


def _hand_written(lines: list[str], typed: list[str], left_out: tuple[str, ...]) -> list[int]:
    """The numbers of the lines that write a typed route's address without the route's name.
    A route left out may share its address with a typed one: its own call, on one line, may write it."""
    shapes = {re.sub(r"\{\w+\}", "{}", route.split(" ", 1)[1]) for route in typed}
    by_hand = {re.sub(r"\{\w+\}", "{}", route) for route in left_out}
    found = []
    for number, line in enumerate(lines, 1):
        for _, written in WRITTEN_ADDRESS.findall(line):
            address = re.sub(r"\$\{[^}]*\}", "{}", written.split("?")[0])
            own_call = any(re.search(rf"\b{call}\b", line) and f"{method} {address}" in by_hand for call, method in HAND_CALLS.items())
            if address in shapes and not own_call:
                found.append(number)
    return found


def _hand_written_addresses() -> list[str]:
    """Frontend lines that write a typed route's address without the route's name."""
    typed = typed_routes()
    found = []
    for path in sorted(FRONTEND.rglob("*.ts*")):
        if OUTPUT.parent in path.parents:
            continue
        found += [f"{path.relative_to(FRONTEND).as_posix()}:{number}" for number in _hand_written(path.read_text().splitlines(), typed, LEFT_OUT)]
    return found


def test_the_frontend_types_are_the_ones_the_backend_writes_now():
    assert OUTPUT.read_text() == render(), "a typed route changed: run `python -m util.api_contract` from backend/"


def test_the_routes_guarded_by_name_are_the_ones_in_the_frontend_types():
    assert typed_routes() == re.findall(r"^  '([A-Z]+ /api/[^']*)': ", OUTPUT.read_text(), re.MULTILINE)


def test_the_frontend_calls_a_typed_route_only_by_its_name():
    assert _hand_written_addresses() == []


def test_only_a_left_out_routes_own_call_may_write_an_address_it_shares_with_a_typed_route():
    typed, left_out = ["POST /api/things", "GET /api/things/{thing_id}/parts"], ("GET /api/things",)
    lines = [
        "getData('/api/things', { params })",  # the left-out route's own call
        "postData('/api/things', thing)",  # the typed route, by hand
        "api('POST /api/things', { body: thing })",  # the typed route, by its name
        "getData(`/api/things/${id}/parts`)",  # a typed route no left-out route shares
        "const address = '/api/things'",  # no call beside it to say which route
    ]
    assert _hand_written(lines, typed, left_out) == [2, 4, 5]


def test_models_become_types():
    text = render([_things()])
    assert "export interface Part {\n  name: string\n  size?: number | null\n}\n" in text
    assert (
        "export interface Thing {\n  id: number\n  state: 'on' | 'off'\n  parts: Part[]\n  counts: Record<string, number>\n"
        "  extra: Record<string, unknown>\n  spare: Part | null\n}\n"
    ) in text


def test_a_dict_with_named_keys_becomes_a_type_and_a_key_it_may_leave_out_is_optional():
    text = render([_gauges()])
    assert "export interface Reading {\n  value: number\n  unit?: string\n}\n" in text  # a whole number or a decimal is one `number`
    assert "export interface Gauge {\n  readings: Reading[]\n}\n" in text


def test_a_route_lists_its_path_query_body_and_answer():
    text = render([_things()])
    assert "  'GET /api/things/{thing_id}/parts': { path: { thing_id: number }; query?: { limit?: number; name?: string | null }; response: Part[] }\n" in text
    assert "  'PATCH /api/things/{thing_id}': { path: { thing_id: string }; query: { force: boolean }; body: Part; response: Thing }\n" in text
    assert "  'DELETE /api/things/{thing_id}': { path: { thing_id: number }; response: void }\n" in text
    assert typed_routes([_things()]) == ["PATCH /api/things/{thing_id}", "DELETE /api/things/{thing_id}", "GET /api/things/{thing_id}/parts"]


def test_a_route_left_out_has_no_type_and_its_address_may_be_written_by_hand():
    left_out = ["DELETE /api/things/{thing_id}"]

    assert typed_routes([_things()], left_out) == ["PATCH /api/things/{thing_id}", "GET /api/things/{thing_id}/parts"]
    assert "DELETE" not in render([_things()], left_out)


def test_a_router_joins_a_group_of_routes_at_a_time():
    router = _things()
    _no_return_type(router)
    waiting = ["GET /api/things", "PATCH /api/things/{thing_id}"]

    assert typed_routes([router], waiting) == ["DELETE /api/things/{thing_id}", "GET /api/things/{thing_id}/parts"]
    text = render([router], waiting)
    # A model only a waiting route uses is not written yet
    assert "export interface Part {" in text and "export interface Thing {" not in text
    with pytest.raises(Unsupported, match="GET /api/things: the route does not say what it answers"):
        render([router], waiting[1:])


def _routes_of_the_typed_routers() -> set[str]:
    return {name for router in TYPED_ROUTERS for route in router.routes for name in route_names(route)}


def test_every_route_left_out_is_a_typed_routers_own_and_one_the_writer_cannot_type():
    assert set(NOT_TYPED) <= _routes_of_the_typed_routers()

    for name in NOT_TYPED:
        with pytest.raises(Unsupported, match=re.escape(name)):
            render(left_out=[other for other in LEFT_OUT if other != name])


def test_every_route_waiting_its_turn_is_a_typed_routers_own_and_on_one_list_only():
    assert set(NOT_YET_TYPED) <= _routes_of_the_typed_routers()
    assert not set(NOT_YET_TYPED) & set(NOT_TYPED)
    assert len(set(LEFT_OUT)) == len(LEFT_OUT)


def test_an_answer_model_has_a_field_with_a_default_as_always_there():
    text = render([_knobs()])
    # Answered, the field is always sent. In a body it may still be left out
    assert "export interface KnobOutput {\n  name: string\n  level: number\n}\n" in text
    assert "export interface KnobInput {\n  name: string\n  level?: number\n}\n" in text
    assert "  'GET /api/knobs': { response: KnobOutput | null }\n" in text
    assert "  'POST /api/knobs': { body: KnobInput; response: KnobOutput }\n" in text


def _models_from(model: type) -> set[type]:
    return {found for direct in model.__subclasses__() for found in (direct, *_models_from(direct))}


def _dicts_that_leave_keys_out(held: Any, seen: set[Any]) -> list[str]:
    """The dicts with named keys right inside a type, in a list or a union or one another, that may leave a key out."""
    if not is_typeddict(held):
        return [name for part in get_args(held) for name in _dicts_that_leave_keys_out(part, seen)]
    if held in seen:
        return []
    seen.add(held)
    inside = [name for part in get_type_hints(held).values() for name in _dicts_that_leave_keys_out(part, seen)]
    return ([held.__name__] if held.__optional_keys__ else []) + inside


def test_an_answer_model_holds_no_dict_with_a_key_it_may_leave_out():
    # Right inside such a model, pydantic describes that key as always there, and the frontend's types would say so too
    found = {
        f"{model.__name__}.{name} holds {held}"
        for model in _models_from(AnswerModel)
        for name, field in model.model_fields.items()
        for held in _dicts_that_leave_keys_out(field.annotation, set())
    }
    assert found == set()


def _dicts_held(held: Any, seen: set[Any]) -> list[Any]:
    """Every dict with named keys a type holds at any depth: in a model, a list or a union, or in one another."""
    model = isinstance(held, type) and not get_args(held) and issubclass(held, BaseModel)
    if not (model or is_typeddict(held)):
        return [found for part in get_args(held) for found in _dicts_held(part, seen)]
    if held in seen:
        return []
    seen.add(held)
    parts = [field.annotation for field in held.model_fields.values()] if model else get_type_hints(held).values()
    return ([] if model else [held]) + [found for part in parts for found in _dicts_held(part, seen)]


def test_a_dict_a_typed_route_answers_says_what_it_does_with_a_key_it_does_not_name():
    # Left unsaid, such a key is dropped in silence. A dict made from another does not take the other's setting
    answers = [getattr(route, "response_model", None) for router in TYPED_ROUTERS for route in router.routes if not route_names(route) & set(LEFT_OUT)]
    seen: set[Any] = set()
    unsaid = {held.__name__ for answer in answers for held in _dicts_held(answer, seen) if "extra" not in getattr(held, "__pydantic_config__", {})}
    assert seen
    assert unsaid == set()


@pytest.mark.parametrize(
    ("build", "reason"),
    [
        (_no_return_type, "does not say what it answers"),
        (_dict_of_anything, "does not say what it answers"),
        (_list_of_dicts_of_anything, "does not say what it answers"),
        (_text_answer, "only JSON answers are typed"),
        (_header, "only path and query parameters are typed"),
        (_file_upload, "only JSON bodies are typed"),
    ],
)
def test_a_route_that_cannot_be_typed_is_refused(build, reason):
    router = APIRouter(prefix="/api/refused")
    build(router)
    with pytest.raises(Unsupported, match=reason):
        render([router])
