"""Fetches the parent and child series of the library's IGDB collections."""

from collections import defaultdict
from collections.abc import Iterable
from itertools import batched
from typing import Final

from adapters.services.igdb_types import (
    Collection,
    CollectionRelation,
    CollectionRelationTypeID,
    ExpandableField,
)
from handler.database import db_igdb_collection_handler
from handler.metadata import meta_igdb_handler
from logger.logger import log
from models.igdb_collection import (
    IGDBCollection,
    IGDBCollectionRelation,
    IGDBCollectionRelationType,
)
from tasks.registry import SYNC_IGDB_COLLECTIONS_SPEC
from tasks.tasks import PeriodicTask
from utils.context import initialize_context

from . import UpdateStats

# Keeps the `where` clause short, and each answer under IGDB's 500-row cap.
NAME_BATCH_SIZE: Final = 100
IGDB_MAX_ROWS: Final = 500

_COUNTERPART_FIELDS: Final = ("name", "slug", "url")
COLLECTION_FIELDS: Final = (
    *_COUNTERPART_FIELDS,
    "as_parent_relations.type.name",
    *(f"as_parent_relations.child_collection.{f}" for f in _COUNTERPART_FIELDS),
    "as_child_relations.type.name",
    *(f"as_child_relations.parent_collection.{f}" for f in _COUNTERPART_FIELDS),
)


def _quoted(name: str) -> str | None:
    """`name` as an Apicalypse string, or None when IGDB cannot match it.

    IGDB's equality filter does not match a name holding a quote or backslash,
    however it is escaped.
    """
    if '"' in name or "\\" in name:
        return None
    return f'"{name}"'


def _relation_type(relation: CollectionRelation) -> IGDBCollectionRelationType | None:
    relation_type = relation.get("type")
    if not isinstance(relation_type, dict):
        return None
    try:
        return IGDBCollectionRelationType[
            CollectionRelationTypeID(relation_type["id"]).name
        ]
    except KeyError, ValueError:
        return None


def _as_row(collection: Collection) -> IGDBCollection:
    return IGDBCollection(
        igdb_id=collection["id"],
        name=collection.get("name", ""),
        slug=collection.get("slug"),
        url=collection.get("url"),
    )


def _rows_for(
    collection: Collection,
) -> tuple[list[IGDBCollection], list[IGDBCollectionRelation]]:
    """The collection, the other end of each of its relations, and the relations."""
    rows = [_as_row(collection)]
    relations: list[IGDBCollectionRelation] = []

    def add(
        relation: CollectionRelation,
        counterpart: ExpandableField[Collection] | None,
        counterpart_is_parent: bool,
    ) -> None:
        relation_type = _relation_type(relation)
        if not isinstance(counterpart, dict) or relation_type is None:
            return

        rows.append(_as_row(counterpart))
        parent, child = (
            (counterpart, collection)
            if counterpart_is_parent
            else (collection, counterpart)
        )
        relations.append(
            IGDBCollectionRelation(
                igdb_id=relation["id"],
                parent_id=parent["id"],
                child_id=child["id"],
                relation_type=relation_type,
            )
        )

    for relation in collection.get("as_parent_relations", []):
        if isinstance(relation, dict):
            add(relation, relation.get("child_collection"), counterpart_is_parent=False)
    for relation in collection.get("as_child_relations", []):
        if isinstance(relation, dict):
            add(relation, relation.get("parent_collection"), counterpart_is_parent=True)

    return rows, relations


def _unique[T](items: Iterable[T], key: str) -> list[T]:
    return list({getattr(item, key): item for item in items}.values())


class SyncIGDBCollectionsTask(PeriodicTask):
    def __init__(self) -> None:
        super().__init__(SYNC_IGDB_COLLECTIONS_SPEC)

    @initialize_context()
    async def run(self, force: bool = False) -> dict[str, int]:
        if not self.spec.enabled and not force:
            log.info(f"Scheduled {self.spec.description} not enabled, skipping...")
            return UpdateStats().to_dict()

        if not meta_igdb_handler.is_enabled():
            log.info("IGDB is not configured, skipping IGDB collection sync")
            return UpdateStats().to_dict()

        names = db_igdb_collection_handler.get_virtual_collection_names()
        queryable = [name for name in names if _quoted(name)]
        if skipped := len(names) - len(queryable):
            log.warning(f"Skipping {skipped} collection names IGDB cannot be asked for")

        update_stats = UpdateStats()
        update_stats.update(processed=0, total=len(queryable))
        log.info(f"Syncing IGDB relations of {len(queryable)} collections...")

        for batch in batched(queryable, NAME_BATCH_SIZE, strict=False):
            await self._sync_batch(batch)
            update_stats.update(processed=update_stats.processed + len(batch))

        log.info("IGDB collection relations synced")
        return update_stats.to_dict()

    async def _sync_batch(self, names: tuple[str, ...]) -> None:
        quoted = ",".join(q for name in names if (q := _quoted(name)))
        fetched = await meta_igdb_handler.igdb_service.list_collections(
            fields=COLLECTION_FIELDS,
            where=f"name = ({quoted})",
            limit=IGDB_MAX_ROWS,
        )
        # Nothing is stored on a failed request, so a flaky answer cannot
        # erase relations the previous sync found.
        if fetched is None:
            raise RuntimeError("IGDB did not answer the collections request")

        by_name = defaultdict(list)
        for collection in fetched:
            by_name[collection.get("name")].append(collection)

        collections: list[IGDBCollection] = []
        relations: list[IGDBCollectionRelation] = []
        synced_ids: list[int] = []
        for name, matches in by_name.items():
            if len(matches) > 1:
                log.warning(
                    f"Skipping '{name}': {len(matches)} IGDB collections share it"
                )
                # Stored without relations so readers see the name is shared.
                collections.extend(_as_row(match) for match in matches)
                continue
            rows, collection_relations = _rows_for(matches[0])
            collections.extend(rows)
            relations.extend(collection_relations)
            synced_ids.append(matches[0]["id"])

        db_igdb_collection_handler.replace_relations(
            synced_ids,
            _unique(collections, "igdb_id"),
            _unique(relations, "igdb_id"),
        )
        # A capped answer may be missing matches, so it cannot prove one is gone.
        if len(fetched) < IGDB_MAX_ROWS:
            db_igdb_collection_handler.remove_stale_name_matches(
                [name for name in names if _quoted(name)],
                [collection["id"] for collection in fetched],
            )


sync_igdb_collections_task = SyncIGDBCollectionsTask()
