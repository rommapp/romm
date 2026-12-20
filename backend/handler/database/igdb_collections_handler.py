from collections import defaultdict
from collections.abc import Collection, Sequence
from itertools import batched
from typing import NamedTuple

from sqlalchemy import Row, delete, func, or_, select
from sqlalchemy.orm import Session, aliased

from decorators.database import INJECTED_SESSION, begin_session
from handler.auth.rom_visibility import UNRESTRICTED, RomVisibilityFilter
from models.collection import VirtualCollection, VirtualCollectionRom
from models.igdb_collection import (
    IGDBCollection,
    IGDBCollectionRelation,
    IGDBCollectionRelationType,
    RelatedVirtualCollection,
)

from .base_handler import DBBaseHandler

# Keeps each IN list well under every database's bound-parameter limit.
ID_CHUNK_SIZE = 1000

# The virtual collection type IGDB's own collections surface as.
IGDB_COLLECTION_TYPE = "collection"


class RelatedCollections(NamedTuple):
    parents: list[RelatedVirtualCollection]
    children: list[RelatedVirtualCollection]


_RELATION_ORDER = {kind: index for index, kind in enumerate(IGDBCollectionRelationType)}


def _visible_member_counts(
    session: Session, names: Collection[str], visibility: RomVisibilityFilter
) -> dict[str, int]:
    """The visible member count of each named collection the library lists.

    Args:
        names: Names of virtual collections of type `collection`.
        visibility: The ROMs the caller may see.

    Returns:
        The count per name, leaving out names with no visible member.
    """
    listed: set[str] = set()
    counts: dict[str, int] = {}
    for chunk in batched(names, ID_CHUNK_SIZE, strict=False):
        listed.update(
            session.scalars(
                select(VirtualCollection.name).where(
                    VirtualCollection.type == IGDB_COLLECTION_TYPE,
                    VirtualCollection.name.in_(chunk),
                )
            ).all()
        )
        members = visibility.restrict(
            select(VirtualCollectionRom.name, func.count()),
            VirtualCollectionRom.rom_id,
        )
        counts.update(
            {
                name: count
                for name, count in session.execute(
                    members.where(
                        VirtualCollectionRom.type == IGDB_COLLECTION_TYPE,
                        VirtualCollectionRom.name.in_(chunk),
                    ).group_by(VirtualCollectionRom.name)
                ).all()
            }
        )
    return {name: count for name, count in counts.items() if name in listed and count}


def _ids_by_name(session: Session, names: Collection[str]) -> dict[str, list[int]]:
    """The IGDB ids stored under each of `names`, which more than one can share."""
    wanted = set(names)
    ids_by_name: defaultdict[str, list[int]] = defaultdict(list)
    for chunk in batched(wanted, ID_CHUNK_SIZE, strict=False):
        for igdb_id, name in session.execute(
            select(IGDBCollection.igdb_id, IGDBCollection.name).where(
                IGDBCollection.name.in_(chunk)
            )
        ).all():
            # A case-insensitive database also returns near-matches.
            if name in wanted:
                ids_by_name[name].append(igdb_id)
    return ids_by_name


def related_virtual_collections(
    session: Session,
    names: Collection[str],
    visibility: RomVisibilityFilter = UNRESTRICTED,
) -> dict[str, RelatedCollections]:
    """The parent and child virtual collections of each named one, hiding unseen ones.

    Args:
        names: Names of virtual collections of type `collection`.
        visibility: The ROMs the caller may see.

    Returns:
        The relations of each name that has any, keyed by name.
    """
    ids_by_name = _ids_by_name(session, set(names))
    # Two IGDB collections sharing a name can't be told apart by it.
    name_by_id = {ids[0]: name for name, ids in ids_by_name.items() if len(ids) == 1}
    if not name_by_id:
        return {}

    parent, child = aliased(IGDBCollection), aliased(IGDBCollection)
    rows: list[Row[int, int, IGDBCollectionRelationType, str, str]] = []
    for id_chunk in batched(name_by_id, ID_CHUNK_SIZE, strict=False):
        rows.extend(
            session.execute(
                select(
                    IGDBCollectionRelation.parent_id,
                    IGDBCollectionRelation.child_id,
                    IGDBCollectionRelation.relation_type,
                    parent.name,
                    child.name,
                )
                .join(parent, parent.igdb_id == IGDBCollectionRelation.parent_id)
                .join(child, child.igdb_id == IGDBCollectionRelation.child_id)
                .where(
                    or_(
                        IGDBCollectionRelation.parent_id.in_(id_chunk),
                        IGDBCollectionRelation.child_id.in_(id_chunk),
                    )
                )
            ).all()
        )

    # A relation whose ends fall in different chunks is selected by both.
    unique_rows = list(dict.fromkeys(rows))
    related_names = {name for row in unique_rows for name in row[3:]}
    shared = {
        name
        for name, ids in _ids_by_name(session, related_names).items()
        if len(ids) > 1
    }
    counts = _visible_member_counts(session, related_names - shared, visibility)

    def related(
        name: str, relation_type: IGDBCollectionRelationType, own_name: str
    ) -> list[RelatedVirtualCollection]:
        if name == own_name or name not in counts:
            return []
        return [
            RelatedVirtualCollection(
                id=VirtualCollection.make_id(name, IGDB_COLLECTION_TYPE),
                name=name,
                relation_type=relation_type,
                rom_count=counts[name],
            )
        ]

    result: dict[str, RelatedCollections] = {}
    for parent_id, child_id, relation_type, parent_name, child_name in unique_rows:
        kind = IGDBCollectionRelationType(relation_type)
        if child_id in name_by_id:
            entry = result.setdefault(name_by_id[child_id], RelatedCollections([], []))
            entry.parents.extend(related(parent_name, kind, child_name))
        if parent_id in name_by_id:
            entry = result.setdefault(name_by_id[parent_id], RelatedCollections([], []))
            entry.children.extend(related(child_name, kind, parent_name))

    for entry in result.values():
        for side in (entry.parents, entry.children):
            side.sort(key=lambda r: (_RELATION_ORDER[r.relation_type], r.name))
    return {
        name: entry for name, entry in result.items() if entry.parents or entry.children
    }


class DBIGDBCollectionsHandler(DBBaseHandler):
    @begin_session
    def get_virtual_collection_names(
        self, session: Session = INJECTED_SESSION
    ) -> list[str]:
        """The names of the library's IGDB-derived virtual collections."""
        return list(
            session.scalars(
                select(VirtualCollection.name)
                .where(VirtualCollection.type == IGDB_COLLECTION_TYPE)
                .order_by(VirtualCollection.name)
            ).all()
        )

    @begin_session
    def remove_stale_name_matches(
        self,
        names: Collection[str],
        keep_ids: Collection[int],
        session: Session = INJECTED_SESSION,
    ) -> None:
        """Delete stored collections named in `names` that IGDB no longer lists.

        Args:
            names: Names IGDB just answered for in full.
            keep_ids: The IDs IGDB returned for them.
        """
        wanted = set(names)
        keep = set(keep_ids)
        stale: list[int] = []
        for chunk in batched(wanted, ID_CHUNK_SIZE, strict=False):
            stale.extend(
                collection.igdb_id
                for collection in session.scalars(
                    select(IGDBCollection).where(IGDBCollection.name.in_(chunk))
                ).all()
                if collection.name in wanted and collection.igdb_id not in keep
            )
        for id_chunk in batched(stale, ID_CHUNK_SIZE, strict=False):
            session.execute(
                delete(IGDBCollection).where(IGDBCollection.igdb_id.in_(id_chunk))
            )

    @begin_session
    def replace_relations(
        self,
        synced_ids: Collection[int],
        collections: Sequence[IGDBCollection],
        relations: Sequence[IGDBCollectionRelation],
        session: Session = INJECTED_SESSION,
    ) -> None:
        """Store `collections` and make `relations` the only ones touching `synced_ids`.

        Args:
            synced_ids: The collections whose relations IGDB just answered for;
                any relation of theirs missing from `relations` is gone upstream.
            collections: The synced collections and the other end of each relation.
            relations: Every relation of the synced collections.
        """
        for chunk in batched(synced_ids, ID_CHUNK_SIZE, strict=False):
            session.execute(
                delete(IGDBCollectionRelation).where(
                    or_(
                        IGDBCollectionRelation.parent_id.in_(chunk),
                        IGDBCollectionRelation.child_id.in_(chunk),
                    )
                )
            )

        for collection in collections:
            session.merge(collection)
        # The relations reference these rows.
        session.flush()

        for relation in relations:
            session.merge(relation)
