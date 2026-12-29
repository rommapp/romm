"""Rules for every list a request can carry."""

import asyncio
from collections.abc import Callable, Iterator
from typing import Any

import pytest
from fastapi import status
from fastapi.testclient import TestClient
from main import app
from sqlalchemy import event
from tests.auth_helpers import bearer
from tests.factories import make_firmware, make_rom, make_save, make_state

from handler.database import (
    db_memory_card_handler,
    db_save_handler,
    db_state_handler,
)
from handler.database.base_handler import sync_engine
from models.assets import MemoryCard
from models.platform import Platform
from models.rom import Rom
from models.user import User
from utils.validation import MAX_BULK_IDS, MAX_LIST_VALUES

METHODS = ("get", "post", "put", "patch", "delete")


def _unbounded_lists(
    schema: dict[str, Any], schemas: dict[str, Any], where: str, seen: frozenset[str]
) -> Iterator[str]:
    """Where `schema` accepts an array with no `maxItems`."""
    if ref := schema.get("$ref"):
        name = ref.rsplit("/", 1)[-1]
        if name not in seen:
            yield from _unbounded_lists(schemas[name], schemas, where, seen | {name})
        return
    if schema.get("type") == "array" and "maxItems" not in schema:
        yield where
    children = [
        (where, s) for k in ("anyOf", "oneOf", "allOf") for s in schema.get(k, [])
    ]
    children += [(f"{where}.{k}", s) for k, s in schema.get("properties", {}).items()]
    children += [
        (f"{where}[]", schema[k])
        for k in ("items", "additionalProperties")
        if isinstance(schema.get(k), dict)
    ]
    for path, child in children:
        yield from _unbounded_lists(child, schemas, path, seen)


def test_every_list_in_a_request_has_a_maximum_length():
    spec = app.openapi()
    schemas = spec["components"]["schemas"]
    unbounded: set[str] = set()
    for path, item in spec["paths"].items():
        for method in METHODS:
            operation = item.get(method, {})
            inputs = [(p["name"], p["schema"]) for p in operation.get("parameters", [])]
            content = operation.get("requestBody", {}).get("content", {})
            inputs += [("body", media["schema"]) for media in content.values()]
            for name, schema in inputs:
                unbounded |= {
                    f"{method.upper()} {path} {where}"
                    for where in _unbounded_lists(schema, schemas, name, frozenset())
                }

    assert not unbounded, (
        "Type these lists with `BulkIds`, `ValueList` or `QueryValues` from"
        " utils/validation.py, or give them a `max_length`:\n"
        + "\n".join(sorted(unbounded))
    )


@pytest.fixture
def loop_statements() -> Iterator[list[str]]:
    """Every statement run on the event loop, where it holds up all other requests."""
    statements: list[str] = []

    def record(conn: Any, cursor: Any, statement: str, *_: Any) -> None:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return
        statements.append(statement)

    event.listen(sync_engine, "before_cursor_execute", record)
    yield statements
    event.remove(sync_engine, "before_cursor_execute", record)


Rows = Callable[[int], list[int]]


@pytest.fixture
def make_rows(
    request: pytest.FixtureRequest, rom: Rom, platform: Platform, admin_user: User
) -> Rows:
    kind = request.param

    def build(n: int) -> int:
        name = f"row-{n}"
        if kind == "saves":
            return make_save(rom, admin_user, f"{name}.srm").id
        if kind == "states":
            return make_state(rom, admin_user, f"{name}.state").id
        if kind == "firmware":
            return make_firmware(platform, f"{name}.bin").id
        if kind == "roms":
            return make_rom(platform, name, slug=name).id
        return db_memory_card_handler.add_card(
            MemoryCard(user_id=admin_user.id, name=name, emulator="pcsx2")
        ).id

    offset = iter(range(1000))
    return lambda count: [build(next(offset)) for _ in range(count)]


BATCH_DELETES = pytest.mark.parametrize(
    ("make_rows", "path", "field"),
    [
        ("saves", "/api/saves/delete", "saves"),
        ("states", "/api/states/delete", "states"),
        ("cards", "/api/memory-cards/delete", "cards"),
        ("firmware", "/api/firmware/delete", "firmware"),
        ("roms", "/api/roms/delete", "roms"),
    ],
    indirect=["make_rows"],
)


@BATCH_DELETES
def test_a_batch_delete_keeps_its_queries_off_the_event_loop(
    client: TestClient,
    access_token: str,
    loop_statements: list[str],
    make_rows: Rows,
    path: str,
    field: str,
):
    on_loop = []
    # The first request also fills per-process caches.
    for count in (1, 1, 6):
        ids = make_rows(count)
        loop_statements.clear()
        response = client.post(path, json={field: ids}, headers=bearer(access_token))
        assert response.status_code == status.HTTP_200_OK, response.text
        on_loop.append(len(loop_statements))

    assert on_loop[1] == on_loop[2]


@BATCH_DELETES
def test_a_batch_delete_handles_a_repeated_id_once(
    client: TestClient,
    access_token: str,
    executed_statements: list[str],
    make_rows: Rows,
    path: str,
    field: str,
):
    counts = []
    # The first request also fills per-process caches.
    for repeats in (1, 1, 50):
        ids = make_rows(1) * repeats
        executed_statements.clear()
        response = client.post(path, json={field: ids}, headers=bearer(access_token))
        assert response.status_code == status.HTTP_200_OK, response.text
        counts.append(len(executed_statements))

    assert counts[1] == counts[2]


@BATCH_DELETES
def test_a_batch_delete_refuses_more_ids_than_the_maximum(
    client: TestClient, access_token: str, make_rows: Rows, path: str, field: str
):
    response = client.post(
        path,
        json={field: list(range(1, MAX_BULK_IDS + 2))},
        headers=bearer(access_token),
    )

    assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT


def test_a_batch_delete_with_another_users_id_removes_nothing(
    client: TestClient,
    editor_access_token: str,
    rom: Rom,
    admin_user: User,
    editor_user: User,
):
    others = make_save(rom, admin_user, "theirs.srm")
    own = make_save(rom, editor_user, "mine.srm")
    others_state = make_state(rom, admin_user, "theirs.state")
    own_state = make_state(rom, editor_user, "mine.state")

    saves = client.post(
        "/api/saves/delete",
        json={"saves": [own.id, others.id]},
        headers=bearer(editor_access_token),
    )
    states = client.post(
        "/api/states/delete",
        json={"states": [own_state.id, others_state.id]},
        headers=bearer(editor_access_token),
    )

    assert saves.status_code == status.HTTP_404_NOT_FOUND
    assert states.status_code == status.HTTP_404_NOT_FOUND
    assert db_save_handler.get_save_by_id(own.id) is not None
    assert db_state_handler.get_state_by_id(own_state.id) is not None


def test_a_filter_refuses_more_values_than_the_maximum(
    client: TestClient, access_token: str
):
    too_many = client.get(
        "/api/roms",
        params={"platform_ids": list(range(MAX_LIST_VALUES + 1))},
        headers=bearer(access_token),
    )
    repeated = client.get(
        "/api/roms",
        params={"genres": ["RPG"] * MAX_LIST_VALUES},
        headers=bearer(access_token),
    )

    assert too_many.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT
    assert repeated.status_code == status.HTTP_200_OK
