from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session
from tests.factories import make_rom

from decorators.database import INJECTED_SESSION, begin_session
from models.igdb_collection import (
    IGDBCollection,
    IGDBCollectionRelation,
    IGDBCollectionRelationType,
)
from models.platform import Platform
from models.user import User
from tasks.scheduled.sync_igdb_collections import (
    SyncIGDBCollectionsTask,
    _quoted,
)
from tasks.tasks import TaskType

MODULE = "tasks.scheduled.sync_igdb_collections"


def _zelda() -> dict[str, Any]:
    return {
        "id": 106,
        "name": "The Legend of Zelda",
        "slug": "the-legend-of-zelda",
        "url": "https://www.igdb.com/collections/the-legend-of-zelda",
        "as_parent_relations": [
            {
                "id": 66,
                "type": {"id": 1, "name": "Subseries"},
                "child_collection": {
                    "id": 8993,
                    "name": "The Legend of Zelda: Ocarina of Time",
                },
            },
            {
                "id": 69,
                "type": {"id": 2, "name": "Spin-off Series"},
                "child_collection": {"id": 6463, "name": "Hyrule Warriors"},
            },
        ],
    }


@pytest.fixture
def task() -> SyncIGDBCollectionsTask:
    return SyncIGDBCollectionsTask()


@pytest.fixture(autouse=True)
def enabled():
    with patch(f"{MODULE}.meta_igdb_handler.is_enabled", return_value=True):
        yield


@pytest.fixture
def library(platform: Platform, admin_user: User) -> None:
    for index in range(3):
        make_rom(
            platform,
            f"rom_{index}",
            igdb_metadata={"collections": ["The Legend of Zelda", 'Say "Hi"']},
        )


@pytest.fixture
def list_collections():
    with patch(
        f"{MODULE}.meta_igdb_handler.igdb_service.list_collections",
        new_callable=AsyncMock,
    ) as mock:
        yield mock


def test_is_a_task_type_whose_status_reports_progress(
    task: SyncIGDBCollectionsTask,
):
    assert task.spec.task_type == TaskType.UPDATE


@begin_session
def _stored(session: Session = INJECTED_SESSION):
    collections = {c.igdb_id: c.name for c in session.scalars(select(IGDBCollection))}
    relations = {
        r.igdb_id: (r.parent_id, r.child_id, r.relation_type)
        for r in session.scalars(select(IGDBCollectionRelation))
    }
    return collections, relations


async def test_stores_the_relations_igdb_lists(
    task: SyncIGDBCollectionsTask, library, list_collections
):
    list_collections.return_value = [_zelda()]

    stats = await task.run(force=True)

    collections, relations = _stored()
    assert collections == {
        106: "The Legend of Zelda",
        8993: "The Legend of Zelda: Ocarina of Time",
        6463: "Hyrule Warriors",
    }
    assert relations == {
        66: (106, 8993, IGDBCollectionRelationType.SUBSERIES),
        69: (106, 6463, IGDBCollectionRelationType.SPIN_OFF_SERIES),
    }
    assert stats == {"processed": 1, "total": 1}


async def test_resolves_a_relation_seen_from_the_child(
    task: SyncIGDBCollectionsTask, library, list_collections
):
    list_collections.return_value = [
        {
            "id": 8993,
            "name": "The Legend of Zelda",
            "as_child_relations": [
                {
                    "id": 66,
                    "type": {"id": 1, "name": "Subseries"},
                    "parent_collection": {"id": 106, "name": "Zelda Parent"},
                }
            ],
        }
    ]

    await task.run(force=True)

    _, relations = _stored()
    assert relations == {66: (106, 8993, IGDBCollectionRelationType.SUBSERIES)}


async def test_asks_igdb_only_for_names_it_can_match(
    task: SyncIGDBCollectionsTask, library, list_collections
):
    list_collections.return_value = []

    await task.run(force=True)

    [call] = list_collections.await_args_list
    assert call.kwargs["where"] == 'name = ("The Legend of Zelda")'


async def test_skips_relations_of_an_unknown_type(
    task: SyncIGDBCollectionsTask, library, list_collections
):
    collection = _zelda()
    collection["as_parent_relations"][0]["type"] = {"id": 999, "name": "Mystery"}
    list_collections.return_value = [collection]

    await task.run(force=True)

    _, relations = _stored()
    assert set(relations) == {69}


async def test_skips_a_name_igdb_gives_to_two_collections(
    task: SyncIGDBCollectionsTask, library, list_collections
):
    list_collections.return_value = [_zelda(), {**_zelda(), "id": 107}]

    await task.run(force=True)

    collections, relations = _stored()
    assert collections == {106: "The Legend of Zelda", 107: "The Legend of Zelda"}
    assert relations == {}


async def test_a_shared_name_stays_shared_when_another_series_relates_to_one(
    task: SyncIGDBCollectionsTask, platform: Platform, library, list_collections
):
    for index in range(3):
        make_rom(
            platform,
            f"warriors_{index}",
            igdb_metadata={"collections": ["Hyrule Warriors"]},
        )
    list_collections.return_value = [
        _zelda(),
        {"id": 6463, "name": "Hyrule Warriors"},
        {"id": 9999, "name": "Hyrule Warriors"},
    ]

    await task.run(force=True)

    collections, _ = _stored()
    shared = [
        igdb_id for igdb_id, name in collections.items() if name == "Hyrule Warriors"
    ]
    assert sorted(shared) == [6463, 9999]


async def test_a_shared_name_that_becomes_unique_gets_its_relations(
    task: SyncIGDBCollectionsTask, library, list_collections
):
    list_collections.return_value = [_zelda(), {**_zelda(), "id": 107}]
    await task.run(force=True)

    list_collections.return_value = [_zelda()]
    await task.run(force=True)

    collections, relations = _stored()
    assert 107 not in collections
    assert set(relations) == {66, 69}


async def test_a_capped_answer_does_not_remove_stored_collections(
    task: SyncIGDBCollectionsTask, library, list_collections
):
    list_collections.return_value = [_zelda(), {**_zelda(), "id": 107}]
    await task.run(force=True)

    with patch(f"{MODULE}.IGDB_MAX_ROWS", 1):
        list_collections.return_value = [_zelda()]
        await task.run(force=True)

    collections, _ = _stored()
    assert 107 in collections


async def test_a_failed_request_keeps_what_the_last_sync_stored(
    task: SyncIGDBCollectionsTask, library, list_collections
):
    list_collections.return_value = [_zelda()]
    await task.run(force=True)

    list_collections.return_value = None
    with pytest.raises(RuntimeError):
        await task.run(force=True)

    collections, relations = _stored()
    assert len(collections) == 3
    assert set(relations) == {66, 69}


async def test_a_relation_igdb_dropped_is_removed(
    task: SyncIGDBCollectionsTask, library, list_collections
):
    list_collections.return_value = [_zelda()]
    await task.run(force=True)

    trimmed = _zelda()
    trimmed["as_parent_relations"].pop()
    list_collections.return_value = [trimmed]
    await task.run(force=True)

    _, relations = _stored()
    assert set(relations) == {66}


async def test_does_nothing_without_igdb(
    task: SyncIGDBCollectionsTask, library, list_collections
):
    with patch(f"{MODULE}.meta_igdb_handler.is_enabled", return_value=False):
        stats = await task.run(force=True)

    list_collections.assert_not_awaited()
    assert stats == {"processed": 0, "total": 0}


@pytest.mark.parametrize("name", ['Say "Hi"', "Back\\slash"])
def test_quoted_refuses_names_igdb_cannot_match(name: str):
    assert _quoted(name) is None
