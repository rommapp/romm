from collections.abc import Collection
from typing import Any

from sqlalchemy import Select, delete, select, update
from sqlalchemy.orm import Session

from decorators.database import INJECTED_SESSION, begin_session
from models.user_identity import UserIdentity

from .base_handler import DBBaseHandler


class DBUserIdentityHandler(DBBaseHandler):
    @begin_session
    def add_user_identity(
        self,
        identity: UserIdentity,
        session: Session = INJECTED_SESSION,
    ) -> UserIdentity:
        return session.merge(identity)

    @begin_session
    def get_user_identity(
        self,
        id: int,
        *,
        session: Session = INJECTED_SESSION,
    ) -> UserIdentity | None:
        return session.scalar(select(UserIdentity).filter_by(id=id).limit(1))

    @begin_session
    def get_user_identity_by_owner_platform(
        self,
        user_id: int,
        platform_id: int,
        *,
        session: Session = INJECTED_SESSION,
    ) -> UserIdentity | None:
        return session.scalar(
            select(UserIdentity)
            .filter_by(user_id=user_id, platform_id=platform_id)
            .limit(1)
        )

    def _identity_query(
        self,
        *,
        user_id: int,
        platform_ids: Collection[int] | None = None,
        hidden_platform_ids: Collection[int] | None = None,
    ) -> Select[UserIdentity]:
        query = select(UserIdentity).order_by(
            UserIdentity.name.asc(), UserIdentity.file_name.asc()
        )
        query = query.filter(UserIdentity.user_id == user_id)
        if platform_ids:
            query = query.filter(UserIdentity.platform_id.in_(platform_ids))
        if hidden_platform_ids:
            query = query.filter(UserIdentity.platform_id.not_in(hidden_platform_ids))
        return query

    @begin_session
    def list_user_identities(
        self,
        *,
        user_id: int,
        platform_ids: Collection[int] | None = None,
        hidden_platform_ids: Collection[int] | None = None,
        session: Session = INJECTED_SESSION,
    ) -> list[UserIdentity]:
        query = self._identity_query(
            user_id=user_id,
            platform_ids=platform_ids,
            hidden_platform_ids=hidden_platform_ids,
        )
        return list(session.scalars(query).all())

    @begin_session
    def update_user_identity(
        self,
        id: int,
        data: dict[str, Any],
        session: Session = INJECTED_SESSION,
    ) -> UserIdentity:
        session.execute(
            update(UserIdentity)
            .where(UserIdentity.id == id)
            .values(**data)
            .execution_options(synchronize_session="evaluate")
        )
        return session.scalars(select(UserIdentity).filter_by(id=id)).one()

    @begin_session
    def delete_user_identity(
        self,
        id: int,
        session: Session = INJECTED_SESSION,
    ) -> None:
        session.execute(
            delete(UserIdentity)
            .where(UserIdentity.id == id)
            .execution_options(synchronize_session="evaluate")
        )
