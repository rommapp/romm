from collections.abc import Sequence
from datetime import datetime, timezone

from sqlalchemy import and_, delete, func, or_, select
from sqlalchemy.orm import Session

from decorators.database import INJECTED_SESSION, begin_session
from handler.auth.rom_visibility import UNRESTRICTED, RomVisibilityFilter
from models.play_session import PlaySession
from models.rom import Rom

from .base_handler import DBBaseHandler, affected_rows
from .roms_handler import queue_user_cache_bumps


class DBPlaySessionsHandler(DBBaseHandler):
    @begin_session
    def add_sessions(
        self,
        play_sessions: list[PlaySession],
        session: Session = INJECTED_SESSION,
    ) -> list[PlaySession]:
        # Each insert locks its `rom_user` row through a trigger, so one fixed
        # order keeps two devices' batches from deadlocking.
        session.add_all(sorted(play_sessions, key=lambda ps: ps.rom_id or 0))
        session.flush()
        # New sessions change the playtime order even when they are too old to
        # update `rom_user`.
        for user_id in {play_session.user_id for play_session in play_sessions}:
            queue_user_cache_bumps(session, user_id, sort_keys=True)
        return play_sessions

    @begin_session
    def find_existing(
        self,
        user_id: int,
        device_id: str | None,
        rom_start_pairs: list[tuple[int | None, datetime]],
        session: Session = INJECTED_SESSION,
    ) -> set[tuple[int | None, datetime]]:
        """Return which (rom_id, start_time) pairs already exist for this user+device."""
        if not rom_start_pairs:
            return set()

        device_clause = (
            PlaySession.device_id.is_(None)
            if device_id is None
            else PlaySession.device_id == device_id
        )

        rom_clauses = []
        for rom_id, start_time in rom_start_pairs:
            rom_match = (
                PlaySession.rom_id.is_(None)
                if rom_id is None
                else PlaySession.rom_id == rom_id
            )
            rom_clauses.append(and_(rom_match, PlaySession.start_time == start_time))

        stmt = select(
            PlaySession.rom_id,
            PlaySession.start_time,
        ).where(PlaySession.user_id == user_id, device_clause, or_(*rom_clauses))

        return {
            (
                r.rom_id,
                (
                    r.start_time.replace(tzinfo=timezone.utc)
                    if r.start_time.tzinfo is None
                    else r.start_time
                ),
            )
            for r in session.execute(stmt).all()
        }

    @begin_session
    def get_sessions(
        self,
        user_id: int,
        rom_id: int | None = None,
        device_id: str | None = None,
        start_after: datetime | None = None,
        end_before: datetime | None = None,
        limit: int | None = 50,
        offset: int = 0,
        visibility: RomVisibilityFilter = UNRESTRICTED,
        session: Session = INJECTED_SESSION,
    ) -> Sequence[PlaySession]:
        stmt = select(PlaySession).filter_by(user_id=user_id)

        if not visibility.is_unrestricted:
            # Before the slice, so hidden sessions can't shorten a page.
            stmt = stmt.outerjoin(Rom, PlaySession.rom_id == Rom.id).where(
                or_(PlaySession.rom_id.is_(None), and_(*visibility.clauses()))
            )

        if rom_id is not None:
            stmt = stmt.where(PlaySession.rom_id == rom_id)
        if device_id is not None:
            stmt = stmt.where(PlaySession.device_id == device_id)
        if start_after is not None:
            stmt = stmt.where(PlaySession.start_time >= start_after)
        if end_before is not None:
            stmt = stmt.where(PlaySession.start_time <= end_before)

        stmt = stmt.order_by(PlaySession.start_time.desc())
        if limit is not None:
            stmt = stmt.limit(limit)
        stmt = stmt.offset(offset)
        return session.scalars(stmt).all()

    @begin_session
    def get_total_play_time(
        self,
        user_id: int,
        rom_id: int,
        session: Session = INJECTED_SESSION,
    ) -> int:
        totals = self.get_total_play_times(user_id, [rom_id], session=session)
        return totals.get(rom_id, 0)

    @begin_session
    def get_total_play_times(
        self,
        user_id: int,
        rom_ids: Sequence[int],
        session: Session = INJECTED_SESSION,
    ) -> dict[int, int]:
        """Get how long one user has played each ROM, leaving out unplayed ones."""
        if not rom_ids:
            return {}
        rows = session.execute(
            select(PlaySession.rom_id, func.sum(PlaySession.duration_ms))
            .where(PlaySession.user_id == user_id, PlaySession.rom_id.in_(rom_ids))
            .group_by(PlaySession.rom_id)
        ).all()
        return {rom_id: int(total) for rom_id, total in rows if rom_id is not None}

    @begin_session
    def delete_session(
        self,
        session_id: int,
        user_id: int,
        visibility: RomVisibilityFilter,
        session: Session = INJECTED_SESSION,
    ) -> bool:
        stmt = delete(PlaySession).where(
            PlaySession.id == session_id, PlaySession.user_id == user_id
        )
        if not visibility.is_unrestricted:
            visible_roms = select(Rom.id).where(and_(*visibility.clauses()))
            stmt = stmt.where(
                or_(PlaySession.rom_id.is_(None), PlaySession.rom_id.in_(visible_roms))
            )
        result = session.execute(stmt.execution_options(synchronize_session=False))
        deleted = affected_rows(result) > 0
        if deleted:
            queue_user_cache_bumps(session, user_id, sort_keys=True)
        return deleted
