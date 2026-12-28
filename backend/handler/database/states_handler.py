from collections.abc import Collection, Sequence
from typing import Any

from sqlalchemy import Select, delete, desc, or_, select, update
from sqlalchemy.orm import Session

from decorators.database import INJECTED_SESSION, begin_session
from handler.auth.rom_visibility import RomVisibilityFilter
from islands.snapshots.queries import refresh_backup_digests, release_backup
from models.assets import Save, State
from models.base import with_file_name_parts
from models.rom import RomFacets

from .base_handler import DBBaseHandler, affected_rows


class DBStatesHandler(DBBaseHandler):
    @begin_session
    def add_state(
        self,
        state: State,
        session: Session = INJECTED_SESSION,
    ) -> State:
        return session.merge(state)

    @begin_session
    def get_state_by_filename(
        self,
        user_id: int,
        rom_id: int,
        file_name: str,
        session: Session = INJECTED_SESSION,
    ) -> State | None:
        return session.scalar(
            select(State)
            .filter_by(rom_id=rom_id, user_id=user_id, file_name=file_name)
            .limit(1)
        )

    def _states_query(
        self,
        user_id: int,
        rom_ids: Collection[int] | None = None,
        platform_id: int | None = None,
        *,
        visibility: RomVisibilityFilter,
    ) -> Select[State]:
        # A state whose ROM was deleted waits to be reattached; no legacy flow reads it.
        query = (
            select(State).filter_by(user_id=user_id).where(State.rom_id.is_not(None))
        )

        # An empty collection is an explicit empty scope, not an absent filter.
        if rom_ids is not None:
            query = query.filter(State.rom_id.in_(rom_ids))

        if platform_id:
            query = query.join(RomFacets, RomFacets.rom_id == State.rom_id).where(
                RomFacets.platform_id == platform_id, *visibility.facets_clauses()
            )
        else:
            query = visibility.restrict(query, State.rom_id)

        return query

    @begin_session
    def get_states(
        self,
        user_id: int,
        rom_ids: Collection[int] | None = None,
        platform_id: int | None = None,
        *,
        visibility: RomVisibilityFilter,
        session: Session = INJECTED_SESSION,
    ) -> Sequence[State]:
        query = self._states_query(
            user_id=user_id,
            rom_ids=rom_ids,
            platform_id=platform_id,
            visibility=visibility,
        )
        return session.scalars(query).all()

    @begin_session
    def get_state_ids(
        self,
        user_id: int,
        rom_ids: Collection[int] | None = None,
        platform_id: int | None = None,
        *,
        visibility: RomVisibilityFilter,
        session: Session = INJECTED_SESSION,
    ) -> list[int]:
        """Ids only, so no `State` is built and no eager rom or user join fires."""
        query = self._states_query(
            user_id=user_id,
            rom_ids=rom_ids,
            platform_id=platform_id,
            visibility=visibility,
        )
        return list(session.scalars(query.with_only_columns(State.id)).all())

    @begin_session
    def get_state(
        self,
        user_id: int,
        id: int,
        session: Session = INJECTED_SESSION,
    ) -> State | None:
        return session.scalar(
            select(State)
            .filter_by(user_id=user_id, id=id)
            .where(State.rom_id.is_not(None))
            .limit(1)
        )

    @begin_session
    def get_state_by_id(
        self,
        id: int,
        session: Session = INJECTED_SESSION,
    ) -> State | None:
        """Fetch a state by id without scoping to an owner. Used for the
        visibility toggle and community downloads, where the caller may not own
        the state. Mirrors db_screenshot_handler.get_screenshot_by_id."""
        return session.get(State, id)

    @begin_session
    def get_states_by_ids(
        self,
        user_id: int,
        ids: Collection[int],
        session: Session = INJECTED_SESSION,
    ) -> dict[int, State]:
        """The user's states among `ids`, by id."""
        if not ids:
            return {}
        query = select(State).where(State.user_id == user_id, State.id.in_(ids))
        return {state.id: state for state in session.scalars(query).all()}

    @begin_session
    def get_rom_shared_states(
        self,
        rom_id: int,
        user_id: int,
        public_only: bool = False,
        session: Session = INJECTED_SESSION,
    ) -> Sequence[State]:
        """States for a ROM visible to the requesting user: own (public +
        private) plus other users' public ones. Mirrors
        db_screenshot_handler.get_rom_gallery_screenshots."""
        query = select(State).filter(State.rom_id == rom_id)

        if public_only:
            query = query.filter(State.is_public)
        else:
            query = query.filter(or_(State.user_id == user_id, State.is_public))

        query = query.order_by(desc(State.updated_at))
        return session.scalars(query).all()

    @begin_session
    def update_state(
        self,
        id: int,
        data: dict[str, Any],
        touch: bool = True,
        session: Session = INJECTED_SESSION,
    ) -> State:
        """Write `data` onto a state.

        Args:
            touch: False keeps `updated_at`, since annotating is not a write
                to the bytes and device sync reads it to detect staleness.
        """
        data = with_file_name_parts(data)
        if "content_hash" in data:
            # Changed bytes break the pairing with the archive filed at the same exit.
            session.execute(
                update(State)
                .where(
                    State.id == id,
                    State.content_hash.is_distinct_from(data["content_hash"]),
                )
                .values(save_id=None, updated_at=State.updated_at)
            )
        values = data if touch else {**data, "updated_at": State.updated_at}
        session.execute(
            update(State)
            .where(State.id == id)
            .values(**values)
            .execution_options(synchronize_session="evaluate")
        )
        if "content_hash" in data:
            refresh_backup_digests(session, state_id=id)
        return session.scalars(select(State).filter_by(id=id)).one()

    @begin_session
    def pair_with_save(
        self,
        state_id: int,
        state_hash: str | None,
        save_id: int,
        save_hash: str | None,
        session: Session = INJECTED_SESSION,
    ) -> bool:
        """Link a state to its owner's archive of that ROM while both hold their filed bytes.

        Returns:
            Whether the link was written.
        """
        save_unchanged = (
            select(Save.id)
            .where(
                Save.id == save_id,
                Save.content_hash.is_not_distinct_from(save_hash),
                Save.user_id == State.user_id,
                Save.rom_id == State.rom_id,
            )
            .correlate(State)
            .exists()
        )
        result = session.execute(
            update(State)
            .where(
                State.id == state_id,
                State.content_hash.is_not_distinct_from(state_hash),
                save_unchanged,
            )
            .values(save_id=save_id, updated_at=State.updated_at)
            .execution_options(synchronize_session=False)
        )
        return affected_rows(result) > 0

    @begin_session
    def backfill_content_hash(
        self,
        id: int,
        content_hash: str,
        session: Session = INJECTED_SESSION,
    ) -> None:
        """Record a legacy state's hash, unless a rewrite stored one meanwhile."""
        # Keeps updated_at, as the bytes are unchanged.
        session.execute(
            update(State)
            .where(State.id == id, State.content_hash.is_(None))
            .values(content_hash=content_hash, updated_at=State.updated_at)
            .execution_options(synchronize_session=False)
        )

    @begin_session
    def delete_state(
        self,
        id: int,
        session: Session = INJECTED_SESSION,
    ) -> None:
        """Delete a state, releasing it from archival snapshots."""
        release_backup(session, state_id=id)
        session.execute(
            delete(State)
            .where(State.id == id)
            .execution_options(synchronize_session="evaluate")
        )
