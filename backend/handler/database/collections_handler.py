from collections.abc import Collection as AbstractCollection
from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import datetime, timezone
from itertools import batched, chain
from typing import Any

from sqlalchemy import (
    Select,
    and_,
    delete,
    false,
    insert,
    literal,
    or_,
    select,
    union_all,
    update,
)
from sqlalchemy.engine import Row
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import (
    InstrumentedAttribute,
    QueryableAttribute,
    Session,
    load_only,
)
from sqlalchemy.orm.attributes import set_committed_value
from sqlalchemy.sql.elements import ColumnElement

from config import FRONTEND_RESOURCES_PATH
from decorators.database import INJECTED_SESSION, begin_session
from handler.auth.rom_visibility import UNRESTRICTED, RomVisibilityFilter
from handler.database.roms.rom_filters import RomFilterParams
from models.collection import (
    MAX_COLLECTION_COVERS,
    Collection,
    CollectionRom,
    SmartCollection,
    VirtualCollection,
    VirtualCollectionRom,
    cover_urls,
)
from models.rom import Rom, RomFacets
from utils.sql_dialect import json_array_contains_value

from .base_handler import DBBaseHandler, affected_rows

# Collections per statement, to keep any single statement small.
COLLECTIONS_BATCH_SIZE = 100
# How many leading members get their covers read by id before the criteria query runs again.
SMART_COLLECTION_COVERS_BATCH_SIZE = 10 * MAX_COLLECTION_COVERS
# ROMs per statement when reading covers for a whole list of smart collections.
ROM_COVERS_BATCH_SIZE = 1000


class DBCollectionsHandler(DBBaseHandler):
    def _with_members(
        self,
        session: Session,
        collection: Collection | None,
        visibility: RomVisibilityFilter,
    ) -> Collection | None:
        if collection is not None:
            self._load_members(session, [collection], visibility)
        return collection

    def _reload(
        self, session: Session, id: int, visibility: RomVisibilityFilter
    ) -> Collection:
        collection = session.scalars(select(Collection).filter_by(id=id).limit(1)).one()
        self._load_members(session, [collection], visibility)
        return collection

    @begin_session
    def add_collection(
        self,
        collection: Collection,
        *,
        visibility: RomVisibilityFilter,
        session: Session = INJECTED_SESSION,
    ) -> Collection:
        collection = session.merge(collection)
        session.flush()
        return self._reload(session, collection.id, visibility)

    @begin_session
    def get_collection(
        self,
        id: int,
        *,
        visibility: RomVisibilityFilter,
        session: Session = INJECTED_SESSION,
    ) -> Collection | None:
        return self._with_members(
            session,
            session.scalar(select(Collection).filter_by(id=id).limit(1)),
            visibility,
        )

    @begin_session
    def get_collection_by_name(
        self,
        name: str,
        user_id: int,
        *,
        visibility: RomVisibilityFilter,
        session: Session = INJECTED_SESSION,
    ) -> Collection | None:
        return self._with_members(
            session,
            session.scalar(
                select(Collection).filter_by(name=name, user_id=user_id).limit(1)
            ),
            visibility,
        )

    @begin_session
    def get_favorite_collection(
        self,
        user_id: int,
        *,
        visibility: RomVisibilityFilter,
        session: Session = INJECTED_SESSION,
    ) -> Collection | None:
        return self._with_members(
            session,
            session.scalar(
                select(Collection).filter_by(is_favorite=True, user_id=user_id).limit(1)
            ),
            visibility,
        )

    def _collections_query(
        self,
        updated_after: datetime | None = None,
    ) -> Select[Collection]:
        query = select(Collection)

        if updated_after:
            query = query.filter(Collection.updated_at > updated_after)

        return query.order_by(Collection.name.asc())

    @begin_session
    def get_collections(
        self,
        *,
        visibility: RomVisibilityFilter,
        user_id: int | None,
        updated_after: datetime | None = None,
        session: Session = INJECTED_SESSION,
    ) -> Sequence[Collection]:
        """Return the collections with their visible members and capped covers.

        Args:
            visibility: Limits which ROMs count as members and supply covers.
            user_id: Return this user's collections and public ones, or every
                collection for None.
        """
        query = self._collections_query(updated_after=updated_after)
        if user_id is not None:
            query = query.where(
                or_(Collection.user_id == user_id, Collection.is_public.is_(True))
            )
        collections = session.scalars(query).unique().all()
        self._load_members(session, collections, visibility)
        return collections

    def _load_members(
        self,
        session: Session,
        collections: Sequence[Collection],
        visibility: RomVisibilityFilter,
    ) -> None:
        """Fill in each collection's visible and hidden member ids and capped covers."""
        if not collections:
            return

        # Small and large covers are capped separately, so members that have
        # only one size don't use up the other size's slots.
        def covers_select(
            collection_id: int,
            size: str,
            cover: InstrumentedAttribute[str | None],
            shown: list[int],
            hidden: list[int],
        ) -> Select[*tuple[Any, ...]]:
            query = (
                select(
                    CollectionRom.collection_id,
                    CollectionRom.rom_id,
                    literal(size).label("size"),
                    cover.label("cover"),
                )
                .join(Rom, Rom.id == CollectionRom.rom_id)
                .where(CollectionRom.collection_id == collection_id, cover != "")
            )
            # The shorter id list bounds the statement by this collection's size.
            if hidden:
                query = query.where(
                    CollectionRom.rom_id.in_(shown)
                    if len(shown) < len(hidden)
                    else CollectionRom.rom_id.not_in(hidden)
                )
            return query.order_by(CollectionRom.rom_id).limit(MAX_COLLECTION_COVERS)

        # Direct hides are applied in Python: as a NOT IN list, MariaDB turns them
        # into thousands of index ranges. Only the platform and age rules reach SQL.
        row_rules = replace(visibility, hidden_rom_ids=frozenset())
        sizes = {"small": Rom.path_cover_s, "large": Rom.path_cover_l}
        members: dict[int, list[int]] = {c.id: [] for c in collections}
        visible: dict[int, list[int]] = {}
        hidden: dict[int, list[int]] = {}
        covers: dict[tuple[int, str], list[str]] = {}
        for batch in batched(collections, COLLECTIONS_BATCH_SIZE, strict=False):
            members_query = (
                select(CollectionRom.collection_id, CollectionRom.rom_id)
                .where(CollectionRom.collection_id.in_([c.id for c in batch]))
                .order_by(CollectionRom.rom_id)
            )
            for collection_id, rom_id in session.execute(members_query).all():
                members[collection_id].append(rom_id)
            row_visible: set[int] | None = None
            if not row_rules.is_unrestricted:
                row_visible = set(
                    session.scalars(
                        row_rules.restrict(
                            members_query.with_only_columns(CollectionRom.rom_id),
                            CollectionRom.rom_id,
                        )
                    ).all()
                )

            selects = []
            for collection in batch:
                visible[collection.id] = [
                    r
                    for r in members[collection.id]
                    if r not in visibility.hidden_rom_ids
                    and (row_visible is None or r in row_visible)
                ]
                shown = visible[collection.id]
                kept = set(shown)
                hidden[collection.id] = [
                    r for r in members[collection.id] if r not in kept
                ]
                if shown:
                    selects += [
                        covers_select(
                            collection.id, size, cover, shown, hidden[collection.id]
                        )
                        for size, cover in sizes.items()
                    ]
            if not selects:
                continue
            rows = session.execute(union_all(*selects)).all()
            for row in sorted(rows, key=lambda r: r.rom_id):
                covers.setdefault((row.collection_id, row.size), []).append(row.cover)

        for collection in collections:
            collection.loaded_rom_ids = visible[collection.id]
            collection.loaded_hidden_rom_ids = hidden[collection.id]
            collection.loaded_covers_small = covers.get((collection.id, "small"), [])
            collection.loaded_covers_large = covers.get((collection.id, "large"), [])

    @begin_session
    def get_collection_ids(
        self,
        updated_after: datetime | None = None,
        session: Session = INJECTED_SESSION,
    ) -> list[Row[int, int, bool]]:
        """Id, owner and visibility only, so the joined owner load never fires."""
        query = self._collections_query(updated_after=updated_after)
        return list(
            session.execute(
                query.with_only_columns(
                    Collection.id, Collection.user_id, Collection.is_public
                )
            ).all()
        )

    @begin_session
    def update_collection(
        self,
        id: int,
        data: dict[str, Any],
        rom_ids: list[int] | None = None,
        *,
        visibility: RomVisibilityFilter,
        session: Session = INJECTED_SESSION,
    ) -> Collection:
        session.execute(
            update(Collection)
            .where(Collection.id == id)
            .values(**data)
            .execution_options(synchronize_session="evaluate")
        )

        if rom_ids is not None:
            # Delete all existing CollectionRom entries for this collection
            session.execute(
                delete(CollectionRom).where(CollectionRom.collection_id == id)
            )
            # Insert new CollectionRom entries for this collection
            if rom_ids:
                # Filter out rom_ids that no longer exist in the roms table to
                # avoid foreign key constraint violations (e.g. after a rescan)
                valid_rom_ids = set(
                    session.scalars(select(Rom.id).where(Rom.id.in_(rom_ids))).all()
                )
                if valid_rom_ids:
                    session.execute(
                        insert(CollectionRom),
                        [
                            {"collection_id": id, "rom_id": rom_id}
                            for rom_id in valid_rom_ids
                        ],
                    )

        return self._reload(session, id, visibility)

    @begin_session
    def add_roms_to_collection(
        self,
        id: int,
        rom_ids: list[int],
        *,
        visibility: RomVisibilityFilter,
        session: Session = INJECTED_SESSION,
    ) -> Collection:
        if rom_ids:
            valid_rom_ids = set(
                session.scalars(select(Rom.id).where(Rom.id.in_(rom_ids))).all()
            )
            existing_ids = set(
                session.scalars(
                    select(CollectionRom.rom_id).where(
                        CollectionRom.collection_id == id
                    )
                ).all()
            )
            new_ids = valid_rom_ids - existing_ids
            if new_ids:
                try:
                    with session.begin_nested():
                        session.execute(
                            insert(CollectionRom),
                            [
                                {"collection_id": id, "rom_id": rom_id}
                                for rom_id in new_ids
                            ],
                        )
                except IntegrityError:
                    # Concurrent request inserted the same rows; data is consistent
                    pass
                session.execute(
                    update(Collection)
                    .where(Collection.id == id)
                    .values(updated_at=datetime.now(timezone.utc))
                    .execution_options(synchronize_session="evaluate")
                )

        return self._reload(session, id, visibility)

    @begin_session
    def remove_roms_from_collection(
        self,
        id: int,
        rom_ids: list[int],
        *,
        visibility: RomVisibilityFilter,
        session: Session = INJECTED_SESSION,
    ) -> Collection:
        if rom_ids:
            result = session.execute(
                delete(CollectionRom).where(
                    CollectionRom.collection_id == id,
                    CollectionRom.rom_id.in_(rom_ids),
                )
            )
            if affected_rows(result) > 0:
                session.execute(
                    update(Collection)
                    .where(Collection.id == id)
                    .values(updated_at=datetime.now(timezone.utc))
                    .execution_options(synchronize_session="evaluate")
                )

        return self._reload(session, id, visibility)

    @begin_session
    def delete_collection(
        self,
        id: int,
        session: Session = INJECTED_SESSION,
    ) -> None:
        session.execute(
            delete(Collection)
            .where(Collection.id == id)
            .execution_options(synchronize_session="evaluate")
        )

    # Virtual collections
    def _attach_covers(
        self,
        session: Session,
        collections: Sequence[VirtualCollection],
        visibility: RomVisibilityFilter,
    ) -> None:
        """Fill in each collection's covers from its visible membership rows.

        The view deliberately doesn't aggregate covers: on a large library that
        is megabytes of cover paths per request, while callers render a handful.

        Each collection gets its own primary-key lookup capped at
        MAX_COLLECTION_COVERS rows, batched into UNION ALL statements,
        so the cost follows the number of collections rather than the size of
        the library.
        """
        if not collections:
            return

        def covers_select(collection: VirtualCollection) -> Select[*tuple[Any, ...]]:
            query = visibility.restrict(
                select(
                    VirtualCollectionRom.type,
                    VirtualCollectionRom.name,
                    VirtualCollectionRom.path_cover_s,
                    VirtualCollectionRom.path_cover_l,
                ),
                VirtualCollectionRom.rom_id,
            )
            return (
                query.where(
                    VirtualCollectionRom.type == collection.type,
                    VirtualCollectionRom.name == collection.name,
                    or_(
                        VirtualCollectionRom.path_cover_s != "",
                        VirtualCollectionRom.path_cover_l != "",
                    ),
                )
                .order_by(VirtualCollectionRom.rom_id)
                .limit(MAX_COLLECTION_COVERS)
            )

        covers: dict[tuple[str, str], tuple[list[str], list[str]]] = {}
        for batch in batched(collections, COLLECTIONS_BATCH_SIZE, strict=False):
            selects = [covers_select(collection) for collection in batch]
            statement = selects[0] if len(selects) == 1 else union_all(*selects)

            for row in session.execute(statement).all():
                small, large = covers.setdefault((row.type, row.name), ([], []))
                if row.path_cover_s:
                    small.append(row.path_cover_s)
                if row.path_cover_l:
                    large.append(row.path_cover_l)

        for collection in collections:
            small, large = covers.get((collection.type, collection.name), ([], []))
            collection.path_covers_s = small
            collection.path_covers_l = large

    def _only_visible(
        self,
        query: Select[VirtualCollection],
        visibility: RomVisibilityFilter,
        *member_filters: ColumnElement[bool],
    ) -> Select[VirtualCollection]:
        """Narrow `query` to the collections with a member `visibility` keeps."""
        if visibility.is_unrestricted:
            return query
        visible = (
            visibility.restrict(
                select(VirtualCollectionRom.type, VirtualCollectionRom.name),
                VirtualCollectionRom.rom_id,
            )
            .where(*member_filters)
            .group_by(VirtualCollectionRom.type, VirtualCollectionRom.name)
            .subquery()
        )
        return query.join(
            visible,
            and_(
                visible.c.type == VirtualCollection.type,
                visible.c.name == VirtualCollection.name,
            ),
        )

    def _drop_hidden_members(
        self,
        session: Session,
        collections: Sequence[VirtualCollection],
        visibility: RomVisibilityFilter,
    ) -> None:
        """Narrow each collection's members to the ones `visibility` keeps."""
        if visibility.is_unrestricted or not collections:
            return
        hidden = set(visibility.hidden_rom_ids)
        row_hidden = visibility.row_hidden_clause(
            platform_id_col=RomFacets.platform_id, min_age_col=RomFacets.min_age
        )
        if row_hidden is not None:
            hidden.update(
                session.scalars(select(RomFacets.rom_id).where(row_hidden)).all()
            )
        # Committed, so the session never tries to write the view back.
        for collection in collections:
            set_committed_value(collection, "rom_ids", set(collection.rom_ids) - hidden)

    @begin_session
    def get_virtual_collection(
        self,
        id: str,
        visibility: RomVisibilityFilter = UNRESTRICTED,
        session: Session = INJECTED_SESSION,
    ) -> VirtualCollection | None:
        try:
            name, type = VirtualCollection.from_id(id)
        except ValueError:
            return None
        collection = session.scalar(
            select(VirtualCollection).filter_by(name=name, type=type).limit(1)
        )
        if not collection:
            return None
        self._drop_hidden_members(session, [collection], visibility)
        if not collection.rom_ids:
            return None
        self._attach_covers(session, [collection], visibility)

        return collection

    @begin_session
    def get_virtual_collections(
        self,
        type: str,
        limit: int | None = None,
        only_fields: Sequence[QueryableAttribute[Any]] | None = None,
        visibility: RomVisibilityFilter = UNRESTRICTED,
        session: Session = INJECTED_SESSION,
    ) -> Sequence[VirtualCollection]:
        query = (
            self._only_visible(
                select(VirtualCollection).filter(
                    or_(VirtualCollection.type == type, literal(type == "all"))
                ),
                visibility,
                or_(VirtualCollectionRom.type == type, literal(type == "all")),
            )
            .limit(limit)
            .order_by(VirtualCollection.name.asc())
        )

        if only_fields:
            # Identifier-only callers never render covers.
            query = query.options(load_only(*only_fields))
            return session.scalars(query).unique().all()

        collections = session.scalars(query).unique().all()
        self._drop_hidden_members(session, collections, visibility)
        self._attach_covers(session, collections, visibility)

        return collections

    def get_virtual_collection_rom_ids(self, id: str) -> Select[int]:
        """Select the rom ids of a virtual collection, as an indexed subquery."""
        name, type = VirtualCollection.from_id(id)
        return select(VirtualCollectionRom.rom_id).where(
            VirtualCollectionRom.type == type, VirtualCollectionRom.name == name
        )

    # Smart collections
    @begin_session
    def add_smart_collection(
        self,
        smart_collection: SmartCollection,
        session: Session = INJECTED_SESSION,
    ) -> SmartCollection:
        smart_collection = session.merge(smart_collection)
        session.flush()

        return session.scalars(
            select(SmartCollection).filter_by(id=smart_collection.id)
        ).one()

    @begin_session
    def get_smart_collection(
        self,
        id: int,
        session: Session = INJECTED_SESSION,
    ) -> SmartCollection | None:
        return session.scalar(select(SmartCollection).filter_by(id=id).limit(1))

    @begin_session
    def get_smart_collection_by_name(
        self,
        name: str,
        user_id: int,
        session: Session = INJECTED_SESSION,
    ) -> SmartCollection | None:
        return session.scalar(
            select(SmartCollection).filter_by(name=name, user_id=user_id).limit(1)
        )

    def _smart_collections_query(
        self,
        user_id: int | None = None,
        updated_after: datetime | None = None,
    ) -> Select[SmartCollection]:
        query = select(SmartCollection).order_by(SmartCollection.name.asc())

        if user_id is not None:
            # Get user's smart collections and public ones
            query = query.filter(
                (SmartCollection.user_id == user_id) | SmartCollection.is_public
            )

        if updated_after:
            query = query.filter(SmartCollection.updated_at > updated_after)

        return query

    @begin_session
    def get_smart_collections(
        self,
        user_id: int | None = None,
        updated_after: datetime | None = None,
        session: Session = INJECTED_SESSION,
    ) -> Sequence[SmartCollection]:
        query = self._smart_collections_query(
            user_id=user_id, updated_after=updated_after
        )
        return session.scalars(query).unique().all()

    @begin_session
    def get_smart_collection_ids(
        self,
        user_id: int | None = None,
        updated_after: datetime | None = None,
        session: Session = INJECTED_SESSION,
    ) -> list[int]:
        """Ids only, so no `SmartCollection` is built and no eager user join fires."""
        query = self._smart_collections_query(
            user_id=user_id, updated_after=updated_after
        )
        return list(session.scalars(query.with_only_columns(SmartCollection.id)).all())

    @begin_session
    def get_smart_collections_for_rom(
        self,
        rom_id: int,
        user_id: int,
        session: Session = INJECTED_SESSION,
    ) -> Sequence[SmartCollection]:
        # Membership is a cached JSON array of rom ids on the collection, so
        # push containment + visibility into SQL rather than loading every
        # collection's rom_ids blob into Python and scanning it (see #3934).
        return (
            session.scalars(
                select(SmartCollection)
                .where(
                    json_array_contains_value(SmartCollection.rom_ids, rom_id),
                    or_(
                        SmartCollection.user_id == user_id,
                        SmartCollection.is_public,
                    ),
                )
                .options(
                    load_only(
                        SmartCollection.id,
                        SmartCollection.name,
                        SmartCollection.is_public,
                    )
                )
                .order_by(SmartCollection.name.asc())
            )
            .unique()
            .all()
        )

    @begin_session
    def update_smart_collection(
        self,
        id: int,
        data: dict[str, Any],
        session: Session = INJECTED_SESSION,
    ) -> SmartCollection:
        session.execute(
            update(SmartCollection)
            .where(SmartCollection.id == id)
            .values(**data)
            .execution_options(synchronize_session="evaluate")
        )

        return session.scalars(select(SmartCollection).filter_by(id=id)).one()

    @begin_session
    def delete_smart_collection(
        self,
        id: int,
        session: Session = INJECTED_SESSION,
    ) -> None:
        session.execute(
            delete(SmartCollection)
            .where(SmartCollection.id == id)
            .execution_options(synchronize_session="evaluate")
        )

    def build_smart_collection_query[S: Select[*tuple[Any, ...]]](
        self,
        *,
        query: S,
        smart_collection: SmartCollection,
        user_id: int | None,
        visibility: RomVisibilityFilter,
        session: Session,
    ) -> S:
        """Apply a smart collection's stored criteria to a ROM query.

        The criteria are `filter_roms`'s own vocabulary, so membership composes
        into SQL and the database can return just the page being viewed, rather
        than the whole matching library being assembled in Python first (#4029).

        Relationships are not eager-loaded, so the result is for filtering, not
        for serializing ROMs. The caller owns the query's joins, including
        `RomUser` for the per-user criteria (favorite, statuses, saves, states).
        """
        from handler.database import db_rom_handler

        filters = RomFilterParams.from_stored_criteria(smart_collection.filter_criteria)
        if filters is None:
            # Criteria the model rejects: match nothing rather than drop the
            # constraint, which would show more than the collection claims.
            return query.filter(false())

        return db_rom_handler.filter_roms(
            query=query,
            filters=filters,
            user_id=user_id,
            collection_user_id=smart_collection.user_id,
            include_related=False,
            visibility=visibility,
            session=session,
        )

    def _smart_collection_members_query(
        self,
        smart_collection: SmartCollection,
        *,
        user_id: int | None,
        visibility: RomVisibilityFilter,
        session: Session,
    ) -> Select[*tuple[Any, ...]]:
        """Build the collection's criteria as a ROM query, sorted in the collection's own order."""
        from handler.database import db_rom_handler

        criteria = smart_collection.filter_criteria
        query, _ = db_rom_handler.get_roms_query(
            order_by=criteria.get("order_by", "name"),
            order_dir=criteria.get("order_dir", "asc"),
            search_term=criteria.get("search_term"),
            user_id=user_id,
        )
        return self.build_smart_collection_query(
            query=query,
            smart_collection=smart_collection,
            user_id=user_id,
            visibility=visibility,
            session=session,
        )

    @begin_session
    def get_smart_collection_members(
        self,
        smart_collection: SmartCollection,
        user_id: int | None = None,
        *,
        visibility: RomVisibilityFilter,
        session: Session = INJECTED_SESSION,
    ) -> Sequence[int]:
        """Every visible member's id in collection order, selected alone so a sort-key index can serve it."""
        members_query = self._smart_collection_members_query(
            smart_collection, user_id=user_id, visibility=visibility, session=session
        ).with_only_columns(Rom.id)

        return session.scalars(members_query).all()

    @begin_session
    def get_smart_collection_covers(
        self,
        smart_collection: SmartCollection,
        rom_ids: Sequence[int],
        *,
        user_id: int | None,
        visibility: RomVisibilityFilter,
        session: Session = INJECTED_SESSION,
    ) -> tuple[list[str], list[str]]:
        """Up to MAX_COLLECTION_COVERS small and large cover paths each, in collection order."""
        head = rom_ids[:SMART_COLLECTION_COVERS_BATCH_SIZE]
        if not head:
            return [], []

        rows = session.execute(
            select(Rom.id, Rom.path_cover_s, Rom.path_cover_l).where(
                Rom.id.in_(head), *visibility.clauses()
            )
        ).all()
        by_id = {row.id: row for row in rows}
        ordered = [by_id[rom_id] for rom_id in head if rom_id in by_id]
        small = [r.path_cover_s for r in ordered if r.path_cover_s]
        large = [r.path_cover_l for r in ordered if r.path_cover_l]

        if len(rom_ids) > len(head):
            criteria = self._smart_collection_members_query(
                smart_collection,
                user_id=user_id,
                visibility=visibility,
                session=session,
            )

            def first_covers(cover: InstrumentedAttribute[str | None]) -> list[str]:
                # One query with a limit, however few of the remaining members have covers.
                paths = session.scalars(
                    criteria.with_only_columns(cover)
                    .where(cover != "")
                    .limit(MAX_COLLECTION_COVERS)
                ).all()
                return [path for path in paths if path]

            if len(small) < MAX_COLLECTION_COVERS:
                small = first_covers(Rom.path_cover_s)
            if len(large) < MAX_COLLECTION_COVERS:
                large = first_covers(Rom.path_cover_l)
        return small[:MAX_COLLECTION_COVERS], large[:MAX_COLLECTION_COVERS]

    @begin_session
    def get_visible_smart_collection_covers(
        self,
        collections: Sequence[SmartCollection],
        hidden_rom_ids: AbstractCollection[int],
        session: Session = INJECTED_SESSION,
    ) -> dict[int, tuple[list[str], list[str]]]:
        """Each collection's small and large cover URLs, from its members outside `hidden_rom_ids`."""
        visible = {
            c.id: [r for r in c.rom_ids if r not in hidden_rom_ids] for c in collections
        }
        heads = {
            id: rom_ids[:SMART_COLLECTION_COVERS_BATCH_SIZE]
            for id, rom_ids in visible.items()
        }
        rom_ids = set(chain.from_iterable(heads.values()))
        covers = {
            row.id: row
            for batch in batched(rom_ids, ROM_COVERS_BATCH_SIZE, strict=False)
            for row in session.execute(
                select(Rom.id, Rom.path_cover_s, Rom.path_cover_l).where(
                    Rom.id.in_(batch)
                )
            ).all()
        }

        def urls(
            collection: SmartCollection, cover: InstrumentedAttribute[str | None]
        ) -> list[str]:
            head = heads[collection.id]
            paths = [
                path
                for rom_id in head
                if rom_id in covers and (path := getattr(covers[rom_id], cover.key))
            ]
            for batch in batched(
                visible[collection.id][len(head) :], ROM_COVERS_BATCH_SIZE, strict=False
            ):
                if len(paths) >= MAX_COLLECTION_COVERS:
                    break
                found = {
                    row[0]: row[1]
                    for row in session.execute(
                        select(Rom.id, cover).where(Rom.id.in_(batch), cover != "")
                    ).all()
                }
                paths += [path for rom_id in batch if (path := found.get(rom_id))]
            return cover_urls(paths[:MAX_COLLECTION_COVERS], collection.updated_at)

        return {
            c.id: (urls(c, Rom.path_cover_s), urls(c, Rom.path_cover_l))
            for c in collections
        }

    def _owner_visibilities(
        self, user_ids: AbstractCollection[int], *, session: Session
    ) -> dict[int, RomVisibilityFilter]:
        from handler.database import db_permission_handler

        return db_permission_handler.get_user_visibilities(
            user_ids, include_disabled=True, session=session
        )

    @begin_session
    def refresh_smart_collection(
        self,
        id: int,
        *,
        owner_visibility: RomVisibilityFilter | None = None,
        session: Session = INJECTED_SESSION,
    ) -> SmartCollection | None:
        """Recompute a smart collection's cached membership columns, as its owner sees them.

        Args:
            owner_visibility: The owner's visibility, when the caller already read it.
        """
        smart_collection = session.scalar(
            select(SmartCollection).filter_by(id=id).limit(1)
        )
        if not smart_collection:
            return None

        owner_id = smart_collection.user_id
        if owner_visibility is None:
            owner_visibility = self._owner_visibilities([owner_id], session=session)[
                owner_id
            ]
        rom_ids = list(
            self.get_smart_collection_members(
                smart_collection,
                user_id=owner_id,
                visibility=owner_visibility,
                session=session,
            )
        )
        small, large = self.get_smart_collection_covers(
            smart_collection,
            rom_ids,
            user_id=owner_id,
            visibility=owner_visibility,
            session=session,
        )
        covers_small = [f"{FRONTEND_RESOURCES_PATH}/{c}" for c in small]
        covers_large = [f"{FRONTEND_RESOURCES_PATH}/{c}" for c in large]

        # Compare without the cache-buster: it is read from `updated_at` before
        # the write bumps it, so a stored URL never carries the row's current
        # timestamp and comparing whole URLs would rewrite on every refresh.
        if (
            smart_collection.rom_ids == rom_ids
            and [u.split("?", 1)[0] for u in smart_collection.path_covers_small]
            == covers_small
            and [u.split("?", 1)[0] for u in smart_collection.path_covers_large]
            == covers_large
        ):
            return smart_collection

        timestamp = smart_collection.updated_at
        return self.update_smart_collection(
            id,
            {
                "rom_ids": rom_ids,
                "path_covers_small": [f"{c}?ts={timestamp}" for c in covers_small],
                "path_covers_large": [f"{c}?ts={timestamp}" for c in covers_large],
            },
            session=session,
        )

    @begin_session
    def refresh_smart_collections(
        self,
        *,
        user_ids: AbstractCollection[int] | None = None,
        session: Session = INJECTED_SESSION,
    ) -> int:
        """Refresh every smart collection, e.g. once the library has changed.

        Args:
            user_ids: Refresh only these users' collections, for a change in what they can see.
        """
        query = select(SmartCollection.id, SmartCollection.user_id)
        if user_ids is not None:
            query = query.where(SmartCollection.user_id.in_(user_ids))
        rows = session.execute(query).all()
        visibilities = self._owner_visibilities(
            {row.user_id for row in rows}, session=session
        )
        for row in rows:
            self.refresh_smart_collection(
                row.id, owner_visibility=visibilities[row.user_id], session=session
            )

        return len(rows)

    @begin_session
    def refresh_smart_collections_scoped_to(
        self,
        collection_id: int,
        session: Session = INJECTED_SESSION,
    ) -> None:
        """Refresh the smart collections whose criteria name `collection_id`, since
        sharing, unsharing or deleting it changes what their criteria match."""
        rows = session.execute(
            select(SmartCollection.id, SmartCollection.filter_criteria)
        ).all()
        for smart_collection_id, criteria in rows:
            # A raw match, so rows with unrelated invalid criteria stay unparsed.
            if isinstance(criteria, Mapping) and str(
                criteria.get("collection_id")
            ) == str(collection_id):
                self.refresh_smart_collection(smart_collection_id, session=session)

    @begin_session
    def refresh_smart_collections_for_roms(
        self,
        rom_ids: Sequence[int],
        membership_only: bool = False,
        *,
        user_id: int | None = None,
        criterion: str | None = None,
        session: Session = INJECTED_SESSION,
    ) -> None:
        """Refresh the collections a handful of changed ROMs touch.

        Editing one ROM rarely moves any collection, and asking whether given
        ids match is an indexed lookup, so only the collections that actually
        hold one of them pay for a recount.

        `membership_only` is for changes that leave the ROM row alone, like a
        save, a state, a status or collection membership: nothing about the ROM
        can have moved except whether it matches, so a member that stayed one
        needs no recount. That matters because autosaves land constantly. The
        default suits a library change, where a ROM that stayed a member can
        still have a new name, sort position or cover to reflect.

        Args:
            user_id: Check only this user's collections, for a change only they can see.
            criterion: Check only collections whose criteria set this filter.
        """
        from handler.database import db_rom_handler

        if not rom_ids:
            return

        query = select(SmartCollection)
        if user_id is not None:
            query = query.where(SmartCollection.user_id == user_id)

        candidates = set(rom_ids)
        smart_collections = session.scalars(query).all()
        visibilities = self._owner_visibilities(
            {c.user_id for c in smart_collections}, session=session
        )
        for smart_collection in smart_collections:
            owner_visibility = visibilities[smart_collection.user_id]
            criteria = smart_collection.filter_criteria
            if criterion is not None and (
                not isinstance(criteria, Mapping) or criteria.get(criterion) is None
            ):
                continue
            matching = db_rom_handler.get_smart_collection_matches(
                smart_collection=smart_collection,
                rom_ids=candidates,
                user_id=smart_collection.user_id,
                visibility=owner_visibility,
                session=session,
            )
            cached = candidates & set(smart_collection.rom_ids)
            moved = matching != cached if membership_only else bool(matching or cached)
            if moved:
                self.refresh_smart_collection(
                    smart_collection.id,
                    owner_visibility=owner_visibility,
                    session=session,
                )
