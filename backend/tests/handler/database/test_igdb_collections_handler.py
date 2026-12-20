from sqlalchemy import select
from sqlalchemy.orm import Session
from tests.factories import make_rom

from decorators.database import INJECTED_SESSION, begin_session
from handler.database import db_igdb_collection_handler
from models.igdb_collection import (
    IGDBCollection,
    IGDBCollectionRelation,
    IGDBCollectionRelationType,
)
from models.platform import Platform
from models.user import User


def _collection(igdb_id: int, name: str) -> IGDBCollection:
    return IGDBCollection(igdb_id=igdb_id, name=name, slug=name.lower(), url=None)


def _relation(
    igdb_id: int,
    parent_id: int,
    child_id: int,
    relation_type: IGDBCollectionRelationType = IGDBCollectionRelationType.SUBSERIES,
) -> IGDBCollectionRelation:
    return IGDBCollectionRelation(
        igdb_id=igdb_id,
        parent_id=parent_id,
        child_id=child_id,
        relation_type=relation_type,
    )


@begin_session
def _relation_ids(session: Session = INJECTED_SESSION) -> set[int]:
    return set(session.scalars(select(IGDBCollectionRelation.igdb_id)))


@begin_session
def _collection_names(session: Session = INJECTED_SESSION) -> set[str]:
    return set(session.scalars(select(IGDBCollection.name)))


def test_virtual_collection_names_lists_only_igdb_collections(
    platform: Platform, admin_user: User
):
    for index in range(3):
        make_rom(
            platform,
            f"rom_{index}",
            igdb_metadata={"collections": ["Zelda"]},
            manual_metadata={"franchises": ["Hyrule"]},
        )

    names = db_igdb_collection_handler.get_virtual_collection_names()

    assert "Zelda" in names
    assert "Hyrule" not in names


def test_replace_relations_stores_collections_and_relations():
    db_igdb_collection_handler.replace_relations(
        [1],
        [_collection(1, "Zelda"), _collection(2, "Ocarina")],
        [_relation(10, 1, 2)],
    )

    assert _collection_names() == {"Zelda", "Ocarina"}
    assert _relation_ids() == {10}


def test_replace_relations_drops_relations_igdb_no_longer_lists():
    db_igdb_collection_handler.replace_relations(
        [1],
        [_collection(1, "Zelda"), _collection(2, "Ocarina"), _collection(3, "Tingle")],
        [_relation(10, 1, 2), _relation(11, 1, 3)],
    )

    db_igdb_collection_handler.replace_relations(
        [1], [_collection(1, "Zelda"), _collection(2, "Ocarina")], [_relation(10, 1, 2)]
    )

    assert _relation_ids() == {10}


def test_replace_relations_keeps_relations_of_collections_it_did_not_sync():
    db_igdb_collection_handler.replace_relations(
        [1, 2],
        [_collection(i, f"c{i}") for i in (1, 2, 3, 4)],
        [_relation(10, 1, 2), _relation(20, 3, 4)],
    )

    db_igdb_collection_handler.replace_relations(
        [1], [_collection(1, "c1"), _collection(2, "c2")], []
    )

    assert _relation_ids() == {20}


def test_replace_relations_updates_a_renamed_collection():
    db_igdb_collection_handler.replace_relations([1], [_collection(1, "Old")], [])
    db_igdb_collection_handler.replace_relations([1], [_collection(1, "New")], [])

    assert _collection_names() == {"New"}
