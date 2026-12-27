from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Final

from sqlalchemy import TIMESTAMP, ForeignKey, String, true
from sqlalchemy.orm import Mapped, mapped_column, relationship

from handler.auth.constants import DEVICE_EXCLUDED_SCOPES
from models.base import BaseModel

if TYPE_CHECKING:
    from models.device import Device
    from models.user import User

CLIENT_TOKEN_NAME_MAX_LENGTH: Final = 255


class ClientToken(BaseModel):
    __tablename__ = "client_tokens"
    __table_args__ = {"extend_existing": True}

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(CLIENT_TOKEN_NAME_MAX_LENGTH))
    hashed_token: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    scopes: Mapped[str] = mapped_column(String(1000))
    enabled: Mapped[bool] = mapped_column(default=True, server_default=true())
    expires_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))
    last_used_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True))

    device_id: Mapped[str | None] = mapped_column(
        ForeignKey("devices.id", ondelete="CASCADE"), nullable=True, index=True
    )

    user: Mapped[User] = relationship(lazy="joined", back_populates="client_tokens")
    device: Mapped[Device | None] = relationship(lazy="select")

    def effective_scopes(self, user: User) -> set[str]:
        """The token's scopes that its owner still holds, without user management when it is device-bound."""
        scopes = set(self.scopes.split()) & {str(s) for s in user.oauth_scopes}
        if self.device_id is not None:
            scopes -= DEVICE_EXCLUDED_SCOPES
        return scopes
