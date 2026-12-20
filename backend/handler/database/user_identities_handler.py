from sqlalchemy import delete
from sqlalchemy.orm import Session

from decorators.database import INJECTED_SESSION, begin_session
from models.user_identity import UserIdentity

from .base_handler import DBBaseHandler, affected_rows


class DBUserIdentitiesHandler(DBBaseHandler):
    @begin_session
    def get_identity(
        self,
        user_id: int,
        platform_id: int,
        session: Session = INJECTED_SESSION,
    ) -> UserIdentity | None:
        return session.get(UserIdentity, (user_id, platform_id))

    @begin_session
    def upsert_identity(
        self,
        identity: UserIdentity,
        session: Session = INJECTED_SESSION,
    ) -> UserIdentity:
        merged = session.merge(identity)
        session.flush()
        # Reload so the timestamps carry the database's precision.
        session.refresh(merged)
        return merged

    @begin_session
    def delete_identity(
        self,
        user_id: int,
        platform_id: int,
        session: Session = INJECTED_SESSION,
    ) -> bool:
        """Delete the row; False when there was none."""
        result = session.execute(
            delete(UserIdentity).filter_by(user_id=user_id, platform_id=platform_id)
        )
        return affected_rows(result) > 0
