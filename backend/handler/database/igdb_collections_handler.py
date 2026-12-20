from collections.abc import Collection, Sequence
from itertools import batched

from sqlalchemy import delete, or_, select
from sqlalchemy.orm import Session

from decorators.database import INJECTED_SESSION, begin_session
from models.collection import VirtualCollection
from models.igdb_collection import IGDBCollection, IGDBCollectionRelation

from .base_handler import DBBaseHandler

# Keeps each IN list well under every database's bound-parameter limit.
ID_CHUNK_SIZE = 1000

# The virtual collection type IGDB's own collections surface as.
IGDB_COLLECTION_TYPE = "collection"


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
            )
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
