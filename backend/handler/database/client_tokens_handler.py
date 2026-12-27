from collections.abc import Iterable, Sequence
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.orm import Session, joinedload

from decorators.database import INJECTED_SESSION, begin_session
from models.client_token import ClientToken

from .base_handler import DBBaseHandler, affected_rows

LAST_USED_DEBOUNCE = timedelta(minutes=5)


class DBClientTokensHandler(DBBaseHandler):
    @begin_session
    def add_token(
        self,
        token: ClientToken,
        session: Session = INJECTED_SESSION,
    ) -> ClientToken:
        return session.merge(token)

    @begin_session
    def get_token_by_hash(
        self,
        hashed_token: str,
        session: Session = INJECTED_SESSION,
    ) -> ClientToken | None:
        return session.scalar(
            select(ClientToken).where(ClientToken.hashed_token == hashed_token)
        )

    @begin_session
    def get_tokens_by_user(
        self,
        user_id: int,
        session: Session = INJECTED_SESSION,
    ) -> Sequence[ClientToken]:
        return session.scalars(
            select(ClientToken)
            .where(ClientToken.user_id == user_id)
            .order_by(ClientToken.created_at.desc())
        ).all()

    @begin_session
    def get_token_ids_by_users(
        self,
        user_ids: Iterable[int],
        session: Session = None,  # type: ignore[assignment]
    ) -> Sequence[int]:
        return session.scalars(
            select(ClientToken.id).where(ClientToken.user_id.in_(list(user_ids)))
        ).all()

    @begin_session
    def get_tokens_by_device(
        self,
        device_id: str,
        session: Session = None,  # type: ignore[assignment]
    ) -> Sequence[ClientToken]:
        return session.scalars(
            select(ClientToken).where(ClientToken.device_id == device_id)
        ).all()

    @begin_session
    def get_all_tokens(
        self,
        session: Session = INJECTED_SESSION,
    ) -> Sequence[ClientToken]:
        return (
            session.scalars(
                select(ClientToken)
                .options(joinedload(ClientToken.user))
                .order_by(ClientToken.created_at.desc())
            )
            .unique()
            .all()
        )

    @begin_session
    def delete_token(
        self,
        token_id: int,
        user_id: int | None = None,
        session: Session = INJECTED_SESSION,
    ) -> int:
        stmt = delete(ClientToken).where(ClientToken.id == token_id)
        if user_id is not None:
            stmt = stmt.where(ClientToken.user_id == user_id)

        result = session.execute(stmt.execution_options(synchronize_session="evaluate"))
        return affected_rows(result)

    @begin_session
    def update_last_used(
        self,
        token_id: int,
        session: Session = INJECTED_SESSION,
    ) -> None:
        now = datetime.now(timezone.utc)
        # Debounced in the WHERE clause, so concurrent bumps have no earlier read to race.
        session.execute(
            update(ClientToken)
            .where(
                ClientToken.id == token_id,
                or_(
                    ClientToken.last_used_at.is_(None),
                    ClientToken.last_used_at < now - LAST_USED_DEBOUNCE,
                ),
            )
            .values(last_used_at=now)
            .execution_options(synchronize_session=False)
        )

    @begin_session
    def update_hashed_token(
        self,
        token_id: int,
        new_hash: str,
        user_id: int | None = None,
        session: Session = INJECTED_SESSION,
    ) -> ClientToken | None:
        stmt = (
            update(ClientToken)
            .where(ClientToken.id == token_id)
            .values(hashed_token=new_hash, last_used_at=None)
            .execution_options(synchronize_session="evaluate")
        )

        if user_id is not None:
            stmt = stmt.where(ClientToken.user_id == user_id)

        result = session.execute(stmt)
        if affected_rows(result) == 0:
            return None

        return session.get(ClientToken, token_id)

    @begin_session
    def update_token(
        self,
        current: ClientToken,
        data: dict[str, Any],
        session: Session = INJECTED_SESSION,
    ) -> ClientToken | None:
        """Write the changed fields, or return None if the token's access changed since `current` was read."""
        result = session.execute(
            update(ClientToken)
            .where(
                ClientToken.id == current.id,
                ClientToken.hashed_token == current.hashed_token,
                ClientToken.scopes == current.scopes,
                ClientToken.enabled == current.enabled,
            )
            .values(**data)
            .execution_options(synchronize_session=False)
        )
        if affected_rows(result) == 0:
            return None
        return session.get(ClientToken, current.id)

    @begin_session
    def count_tokens_by_user(
        self,
        user_id: int,
        session: Session = INJECTED_SESSION,
    ) -> int:
        return (
            session.scalar(
                select(func.count())
                .select_from(ClientToken)
                .where(ClientToken.user_id == user_id)
            )
            or 0
        )

    @begin_session
    def get_token(
        self,
        token_id: int,
        user_id: int | None = None,
        session: Session = INJECTED_SESSION,
    ) -> ClientToken | None:
        stmt = select(ClientToken).where(ClientToken.id == token_id)
        if user_id is not None:
            stmt = stmt.where(ClientToken.user_id == user_id)

        return session.scalar(stmt)
