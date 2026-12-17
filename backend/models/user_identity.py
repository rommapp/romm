from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import ForeignKey, Index, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from models.assets import CONTENT_HASH_MAX_LENGTH, BaseAsset

if TYPE_CHECKING:
    from models.platform import Platform
    from models.user import User

IDENTITY_NAME_MAX_LENGTH = 255


class UserIdentity(BaseAsset):
    __tablename__ = "user_identities"
    __table_args__ = (
        UniqueConstraint(
            "user_id", "platform_id", name="uq_user_identities_user_platform"
        ),
        Index("ix_user_identities_user_id", "user_id"),
        Index("ix_user_identities_platform_id", "platform_id"),
        {"extend_existing": True},
    )

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    platform_id: Mapped[int] = mapped_column(
        ForeignKey("platforms.id", ondelete="CASCADE")
    )
    name: Mapped[str] = mapped_column(
        String(length=IDENTITY_NAME_MAX_LENGTH), default=""
    )
    format_version: Mapped[int] = mapped_column(Integer(), default=1)
    content_hash: Mapped[str | None] = mapped_column(
        String(length=CONTENT_HASH_MAX_LENGTH), default=None
    )

    user: Mapped[User] = relationship(lazy="joined", back_populates="user_identities")
    platform: Mapped[Platform] = relationship(
        lazy="joined", back_populates="user_identities"
    )

    def __repr__(self) -> str:
        return self.name or self.file_name
